"""Build a disposable headless OIDC runtime from the reviewed Astral and wheel archives."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tarfile
from urllib.parse import urlsplit
import zipfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("kit", type=Path, help="verified reference-33c8b94 receipt directory")
parser.add_argument("wheels", type=Path, help="authenticated resolved wheel directories")
parser.add_argument("arch", choices=("aarch64", "x86_64"))
parser.add_argument("destination", type=Path, help="new private candidate directory")
args = parser.parse_args()
kit, arch = args.kit, args.arch
if args.destination.exists() or args.destination.is_symlink():
    parser.error("destination must be new")
stdlib = Path("lib/python3.13")
# The profile includes support for the disposable TLS server and unittest harness.
packages = set("""asyncio collections concurrent ctypes email encodings html http importlib json
logging multiprocessing pathlib pydoc_data re sysconfig tomllib unittest urllib xml xmlrpc zipfile zoneinfo""".split())
modules = set("""__future__ _aix_support _colorize _compat_pickle _compression _ios_support _py_abc
_pydatetime _pydecimal _sitebuiltins _strptime _threading_local _weakrefset abc argparse ast base64
bisect calendar codecs colorsys contextlib contextvars copy copyreg dataclasses datetime decimal
difflib dis enum fnmatch fractions functools genericpath getopt getpass gettext glob gzip hashlib
heapq hmac inspect io ipaddress keyword linecache locale lzma mimetypes netrc ntpath numbers opcode
operator os pickle pkgutil platform plistlib posixpath pprint queue quopri random reprlib
secrets selectors shutil signal site socket socketserver ssl stat statistics string struct
subprocess tempfile textwrap threading timeit token tokenize traceback types typing
uuid warnings weakref zipimport bz2 csv configparser doctest pdb bdb cmd code codeop shlex
tarfile stringprep nturl2path _ast_unparse _opcode_metadata runpy _pyio""".split())
extensions = set("""_asyncio _bisect _blake2 _contextvars _csv _ctypes _datetime _decimal _heapq
_json _opcode _pickle _posixsubprocess _queue _random _sha1 _sha2 _sha3 _socket _struct _uuid
array binascii fcntl math select unicodedata zlib""".split())

def digest(b):
    return hashlib.sha256(b).hexdigest()

# Pins bind both the original inputs and the offline readelf results used in the manifest.
# The corresponding signed workflow attestations live in the receiving kit.
pins = {
    "aarch64": (
        "379741f8f934c5a2f9fb5c10797dad753d0fc6e3257411d62033a312a82691ae",
        "1023b20123d3b53c4b218975461544e4460a547d9824711a04b36c0e29fef138",
        "f63226b032864d987f27b01e71e263d23894fead8b3f8fb318715e488f39c2ea",
    ),
    "x86_64": (
        "a87700b610229d34973e5ca5bb468d8b5efc3aa60073988b24d2b8105d54b276",
        "53e6da28fe35be6deb2333a394e520d4bfc93657670ea6442d10b82cc1842acd",
        "b176fd2beec3ef057aec39e0b09886a8294647c873734739ebf76a7ef007ced2",
    ),
}
archive_sha, resolution_sha, elf_sha = pins[arch]

def verified_json(path, expected):
    content = path.read_bytes()
    if digest(content) != expected:
        raise ValueError(f"review input digest differs: {path}")
    return json.loads(content)

meta = json.loads((kit/"review"/f"{arch}.build.json").read_text())
elf = verified_json(kit / "review" / f"{arch}.elf.json", elf_sha)
with TemporaryDirectory(prefix=".oidc-", dir=args.destination.parent) as scratch:
    root = Path(scratch)/"runtime"
    root.mkdir(mode=0o700)
    origins = {}

    def put(path, data, source, mode=0o644):
        if path.is_absolute() or ".." in path.parts or path in origins:
            raise ValueError(path)
        target = root/path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
        origins[path] = {"sha256": digest(data), "input": source, "mode": oct(mode)}
        if data.startswith(b"\x7fELF"):
            entry = elf[source]
            if entry["sha256"] != origins[path]["sha256"]:
                raise ValueError(source)
            origins[path]["elf"] = entry

    # This interpreter exports CPython itself. No selected ELF imports libpython.
    native = {Path("bin/python3.13")}
    links = {}
    notices = {meta["license_path"]}
    for name, variants in meta["build_info"]["extensions"].items():
        for variant in variants:
            if "shared_lib" in variant:
                if name not in extensions:
                    continue
                native.add(Path(variant["shared_lib"]).relative_to("install"))
            notices.update(variant.get("license_paths", []))
            links[name] = variant["links"]
    archive = f"oidc-native-20261211/cpython-3.13.18+20261211-{arch}-unknown-linux-gnu-pgo+lto-full.tar.zst"
    with tarfile.open(kit/"oidc-native-20261211-return.tar") as outer:
        if hashlib.file_digest(outer.extractfile(archive), "sha256").hexdigest() != archive_sha:
            raise ValueError("archive digest")
        with tarfile.open(fileobj=outer.extractfile(archive), mode="r|zst") as runtime:
            for member in runtime:
                if not member.isfile():
                    continue
                name = Path(member.name).relative_to("python")
                if str(name) == "PYTHON.json":
                    if json.load(runtime.extractfile(member)) != meta:
                        raise ValueError("interpreter metadata differs from authenticated archive")
                elif str(name) in notices:
                    put(name, runtime.extractfile(member).read(), member.name)
                elif name.parts[0] == "install":
                    path = name.relative_to("install")
                    selected = path in native
                    if path.is_relative_to(stdlib) and path.suffix == ".py":
                        rel = path.relative_to(stdlib)
                        selected = (len(rel.parts) == 1 and (rel.stem in modules or rel.stem.startswith("_sysconfigdata_"))
                                    or rel.parts[0] in packages and "tests" not in rel.parts)
                    if selected:
                        put(path, runtime.extractfile(member).read(), member.name,
                            0o755 if path.parts[0] == "bin" else 0o644)
    if not all(p in origins for p in native | {Path(n) for n in notices}):
        raise ValueError("incomplete runtime")
    wheel_dir = args.wheels/arch
    wheel_inputs = {}
    for item in verified_json(wheel_dir / "resolution.json", resolution_sha)["install"]:
        info = item["download_info"]
        wheel = wheel_dir/Path(urlsplit(info["url"]).path).name
        sha = digest(wheel.read_bytes())
        if sha != info["archive_info"]["hashes"]["sha256"]:
            raise ValueError(wheel)
        wheel_inputs[wheel.name] = sha
        with zipfile.ZipFile(wheel) as z:
            for member in z.infolist():
                if not member.is_dir():
                    put(stdlib/"site-packages"/member.filename, z.read(member),
                        wheel.name+"/"+member.filename)
    if len(wheel_inputs) != 5:
        raise ValueError("wheel resolution")
    # The Linux cffi wheel recipe statically builds a separate libffi.
    notice = Path("licenses/libffi-3.4.6.txt")
    content = (Path(__file__).parent/notice).read_bytes()
    if digest(content) != "67894089811f93fca47a76f85e017da6f8582d4ba0905963c6e0f1ad6df7a195":
        raise ValueError("libffi 3.4.6 notice digest")
    put(notice, content, "https://github.com/libffi/libffi/blob/3d0ce1e6fcf19f853894862abcbac0ae78a7be60/LICENSE")
    adapter = Path(__file__).with_name("enterprise_oidc.py")
    put(stdlib/"site-packages"/adapter.name, adapter.read_bytes(), "writ/m10/oidc-review/"+adapter.name)
    root.rename(args.destination)
    print(json.dumps(dict(arch=arch, archive=archive_sha, wheels=wheel_inputs,
        core_links=meta["build_info"]["core"]["links"], extension_links=links,
        files={str(p):origins[p] for p in sorted(origins)}), sort_keys=True, indent=1))
