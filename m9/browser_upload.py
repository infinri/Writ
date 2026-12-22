"""Server-rendered review and submission of user-selected documents and repositories."""
from email import policy
from email.parser import BytesHeaderParser
from hashlib import sha256
import hmac
import html
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import knowledge_import as uploader
MAX_BYTES = uploader.MAX_BYTES
MAX_FILES = uploader.MAX_FILES
# Bound multipart framing separately from the original source byte limit.
MAX_POST = MAX_BYTES + 1024 * 1024


def check(ok):
    if not ok:
        raise ValueError("invalid knowledge upload")


def input_tag(key,value):
    return f'<input type="hidden" name="{key}" value="{html.escape(str(value),quote=True)}">'


def file_control(kind):
    options = 'webkitdirectory multiple' if kind=="repository" else ''
    label = "Repository directory" if kind=="repository" else "Document"
    return f'<label>{label}<input type="file" name="files" {options} required></label>'


def form(kind,csrf):
    return (f'<form method="post" enctype="multipart/form-data" action="/upload/{kind}">'
            +input_tag("csrf",csrf)
            +'<label>Source name<input name="source" required></label>'
             '<label>Source version<input name="version" required></label>'
             '<label>Import attempt<input name="attempt" type="number" min="1" value="1" required></label>'
             '<label>Predecessor reference for refresh<input name="refresh"></label>'
            +file_control(kind)+'<button>Review import</button></form>')


def parse(content_type, raw, kind):
    match=re.fullmatch(r'multipart/form-data;\s*boundary=(?:"([A-Za-z0-9._+-]{1,70})"|([A-Za-z0-9._+-]{1,70}))',content_type)
    check(match)
    boundary=b"--"+(match[1] or match[2]).encode("ascii")
    # Parse only the top-level browser parts. File bytes remain opaque, even
    # when a client supplies a message or multipart content type for a file.
    delimiter=re.compile(b"(?:^|\r\n)"+re.escape(boundary)+b"(--)?(?:\r\n|$)")
    parts=delimiter.finditer(raw)
    opening=next(parts,None)
    check(opening and opening.start()==0 and not opening[1])
    start=opening.end()
    fields,files = {},{}
    seen,total,skipped = 0,0,0
    closing=False
    for end in parts:
        check(not closing and end.start()>=start and seen+len(fields)<MAX_FILES+8)
        headers_end=raw.find(b"\r\n\r\n",start,min(end.start(),start+16384))
        check(headers_end!=-1)
        header=BytesHeaderParser(policy=policy.default).parsebytes(raw[start:headers_end]+b"\r\n\r\n")
        check(not header.defects and header.get_content_disposition()=="form-data"
              and len(header.get_all("Content-Disposition",[]))==1 and "Content-Transfer-Encoding" not in header)
        name=header.get_param("name",header="Content-Disposition")
        data=raw[headers_end+4:end.start()]
        start=end.end()
        closing=bool(end[1])
        if name!="files":
            check(name in {"source","version","refresh","attempt","csrf","review","signature"}
                  and name not in fields and header.get_filename() is None and len(data)<=8192)
            fields[name]=data.decode("utf-8")
            continue
        path=header.get_filename()
        check(path and len(path.encode())<=4096 and "\\" not in path and not any(ord(c)<32 for c in path))
        pieces=path.split("/")
        check(all(piece not in ("",".","..") for piece in pieces) and (kind=="repository" or len(pieces)==1))
        seen+=1
        total+=len(data)
        check(seen<=MAX_FILES and total<=MAX_BYTES)
        if any(piece.startswith(".") for piece in pieces) or Path(path).suffix[1:].lower() not in uploader.EXTENSIONS:
            check(kind=="repository")
            skipped+=1
            continue
        check(path not in files and ":" not in path and all(len(piece.encode())<=255 for piece in pieces) and b"\0" not in data)
        data.decode("utf-8")
        files[path]=data
    check(closing and start==len(raw) and files and (kind=="repository" or len(files)==1))
    return fields,sorted(files.items()),skipped


def handle(kind,confirm,content_type,raw,scope,csrf,cookie,expires,send,progress):
    check(kind in ("document","repository"))
    fields,files,skipped=parse(content_type,raw,kind)
    check(hmac.compare_digest(fields.pop("csrf",""),csrf))
    def signature(review):
        return hmac.new(bytes.fromhex(cookie),b"writ-source-upload-review/1\0"+review.encode(),sha256).hexdigest()
    if confirm:
        check(set(fields)=={"review","signature"})
        review=fields["review"]
        check(hmac.compare_digest(signature(review),fields["signature"]))
        approved=json.loads(review)
        check(approved["scope"]==scope and approved["kind"]==kind and time.time()<approved["expires"]<=expires)
        source,version,attempt,refresh=approved["source"],approved["version"],approved["attempt"],approved["refresh"]
    else:
        check(set(fields)=={"source","version","attempt","refresh"} and fields["attempt"].isascii() and fields["attempt"].isdigit())
        source,version,attempt,refresh=fields["source"],fields["version"],int(fields["attempt"]),fields["refresh"] or None
        check(0<attempt<=2**53-1)
    binding=uploader.manifest_binding(source,version,attempt,refresh,kind,files)
    if confirm:
        check(hmac.compare_digest(approved["binding"],binding))
    prefix="knowledge.refresh." if refresh else "knowledge.import."
    receipt=uploader.transfer(source,version,attempt,refresh,kind,files,
                                 lambda action,**args:send(prefix+action,args),preview=not confirm,skipped=skipped,progress=progress if confirm else None)
    job=receipt["job"]["job"]
    from urllib.parse import urlencode
    name="refresh-job" if refresh else "import-job"
    href="/view/"+name+"?"+urlencode({**scope,"job":job})
    link='<a href="'+html.escape(href,quote=True)+'">Inspect import job progress</a>'
    if confirm:
        return "<p>Staged import complete.</p><p>"+link+"</p>"
    review=json.dumps({"scope":scope,"kind":kind,"source":source,"version":version,"attempt":attempt,
                       "refresh":refresh,"binding":binding,"expires":min(int(time.time())+300,expires)},separators=(",",":"))
    return (f'<p>Review {html.escape(source)}, version {html.escape(version)}. {len(files)} supported files, '
            f'{sum(len(data) for _,data in files)} bytes, {skipped} skipped.</p><p>{link} after confirmation.</p>'
            f'<form method="post" enctype="multipart/form-data" action="/upload/confirm-{kind}">'
            +input_tag("csrf",csrf)+input_tag("review",review)+input_tag("signature",signature(review))
            +'<p>Select the same files to confirm the reviewed contents.</p>'+file_control(kind)
            +'<button>Confirm import</button></form>')
