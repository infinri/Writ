"""Inventory a Linux system CPython standard library and Debian-provided native objects."""
import ast
from modulefinder import ModuleFinder
import os
from pathlib import Path
import re
import stat
import subprocess

from service_distribution_bom import binary_digest
from service_platform_notices import package_owners
from service_runtime_bom import INTERPRETERS


MEMBER = "runtime/python-supplied.json"
INVENTORY_LIMIT = 32 * 1024 * 1024


class MissingLibrary(ValueError):
    def __init__(self, path, soname, needs):
        super().__init__(f"unavailable native dependency {soname} of {path}")
        self.soname = soname
        self.needs = needs


def declared_runtime(architecture, path):
    """Resolve DT_NEEDED without importing the module or running the interpreter entry point."""
    env = {"PATH": os.defpath, "LC_ALL": "C"}
    loader = INTERPRETERS[architecture]
    dynamic = subprocess.check_output(["readelf", "-Wd", str(path)], text=True, env=env)
    needed = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", dynamic)
    loader_path = str(Path(loader).resolve(strict=True))
    if path == loader_path and not needed:
        return {}, set()
    listing = subprocess.run([loader, "--list", str(path)], env=env, capture_output=True, text=True)
    if listing.returncode:
        missing = re.search(r"error while loading shared libraries: ([^ /:]+): cannot open shared object file: No such file or directory", listing.stderr)
        if missing:
            raise MissingLibrary(path, missing[1], needed)
        raise ValueError(f"incomplete native dependencies for {path}: {listing.stderr.strip()}")
    resolved = {}
    for line in listing.stdout.splitlines():
        if line.strip() == "statically linked":
            continue
        match = re.fullmatch(r"\s*(?:(\S+) => )?(\S+)?\s*\(0x[0-9a-fA-F]+\)", line)
        if not match:
            raise ValueError(f"unresolved loader entry for {path}: {line}")
        soname, target = match.groups()
        if target is None or target == "linux-vdso.so.1":
            continue
        actual = Path(target)
        if not actual.is_absolute():
            raise ValueError("non-file loader mapping: " + target)
        actual = str(actual.resolve(strict=True))
        if soname and resolved.setdefault(soname, actual) != actual:
            raise ValueError("ambiguous native soname " + soname)
        resolved[target] = actual
    # The loader can list itself without a SONAME binding. Validate every
    # direct DT_NEEDED edge; --list also emits the full transitive resolution.
    resolved.setdefault(Path(loader).name, loader_path)
    for name in needed:
        if name not in resolved:
            raise ValueError(f"unresolved native dependency {name} of {path}")
    return {name: resolved[name] for name in needed}, set(resolved.values())


def runtime_tree(search, tag):
    """Enumerate supplied modules and data, separating interpreter-generated cache files."""
    paths, aliases, caches = set(), {}, {}
    roots = []
    for item in search:
        root = Path(item)
        if not root.is_absolute() or not root.is_relative_to("/usr/lib"):
            raise ValueError("unexpected isolated Python search path: " + str(root))
        if root.suffix == ".zip" and not root.exists():
            continue
        if any(root.is_relative_to(prior) for prior in roots):
            continue
        roots.append(root)

    def visit(path, ancestors):
        resolved = path.resolve(strict=True)
        if resolved.is_dir():
            if resolved in ancestors:
                raise ValueError("cyclic standard library directory")
            for child in sorted(path.iterdir()):
                visit(child, ancestors | {resolved})
            return
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ValueError("unsupported standard library file: " + str(path))
        if path != resolved:
            aliases[str(path)] = str(resolved)
        if path.parent.name == "__pycache__" and path.suffix == ".pyc":
            match = re.fullmatch(r"(.+)\." + re.escape(tag) + r"(?:\.opt-[12])?\.pyc", path.name)
            if not match:
                raise ValueError("unattributed system bytecode: " + str(path))
            source = (path.parent.parent / (match[1] + ".py")).resolve(strict=True)
            caches[str(resolved)] = {"source": str(source), "sha256": binary_digest(resolved)}
        else:
            paths.add(str(resolved))

    for root in roots:
        visit(root, set())
    if not paths or any(cache["source"] not in paths for cache in caches.values()):
        raise ValueError("incomplete system Python source or cache inventory")
    return paths, aliases, caches


def loadable_elf(path):
    with Path(path).open("rb") as stream:
        header = stream.read(18)
    # The stdlib configuration directory can contain relocatable link inputs.
    return (len(header) == 18 and header[:4] == b"\x7fELF" and header[5] == 1
            and int.from_bytes(header[16:18], "little") in {2, 3})


def optional_tk(path, scripts, search, observed):
    # The delivered CLI commands have no GUI mode. A system distribution can
    # still install an unusable Tk extension in the stdlib package. Only this
    # specific extension can be unavailable, and only off the supported paths.
    extension = Path(path)
    if (extension.parent.name != "lib-dynload" or not extension.name.startswith("_tkinter.")
            or path in observed):
        return False
    # ModuleFinder follows conventional import statements. Do not take the
    # optional exception if delivered code uses dynamic import machinery.
    for script in scripts:
        tree = ast.parse(script.read_bytes(), filename=str(script))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in {"__import__", "exec", "eval"}:
                return False
            if isinstance(node, ast.Import) and any(a.name.split(".")[0] in {"importlib", "runpy"} for a in node.names):
                return False
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in {"importlib", "runpy"}:
                return False
    finder = ModuleFinder(path=[*sorted({str(script.parent) for script in scripts}), *search])
    for script in scripts:
        finder.run_script(str(script))
    gui = {"tkinter", "_tkinter", "idlelib", "turtle", "turtledemo"}
    return not gui.intersection(finder.modules.keys() | finder.badmodules.keys())


def supplied_runtime(architecture, interpreter, search, tag, scripts, observed):
    paths, aliases, caches = runtime_tree(search, tag)
    executable = str(Path(interpreter).resolve(strict=True))
    if interpreter != executable:
        aliases[interpreter] = executable
    roots = {executable} | {path for path in paths if loadable_elf(path)}
    native = set()
    packages = set()
    edges = {}
    unavailable = {}
    todo = roots.copy()
    while todo:
        batch = todo - native
        if not batch:
            break
        native.update(batch)
        todo = set()
        for path in sorted(batch):
            try:
                direct, closure = declared_runtime(architecture, path)
            except MissingLibrary as exc:
                if path not in roots or not optional_tk(path, scripts, search, observed):
                    raise
                unavailable[path] = {"needed": exc.needs, "missing": exc.soname}
                continue
            edges[path] = direct
            todo.update(closure - native)
        # Include ELF libraries provided by the same installed packages (e.g.
        # NSS, glibc conversion modules and packaged OpenSSL providers), even
        # when an operator invocation has not loaded them.
        owners = set(package_owners(batch).values()) - packages
        packages.update(owners)
        for owner in sorted(owners):
            for item in subprocess.check_output(["dpkg-query", "-L", owner], text=True).splitlines():
                path = Path(item)
                if re.search(r"\.so(?:\.[0-9][A-Za-z0-9.-]*)?$", path.name) and path.is_file():
                    real = str(path.resolve(strict=True))
                    if real not in native and loadable_elf(real):
                        todo.add(real)
    files = {name: binary_digest(Path(name)) for name in sorted(paths | native)}
    return {"interpreter": executable, "search_paths": search, "stdlib_files": sorted(paths),
            "aliases": aliases, "bytecode_caches": caches,
            "native_roots": sorted(roots), "native_needed": edges, "native_packages": sorted(packages),
            "unavailable_optional_extensions": unavailable}, files
