"""``usi scan``: the identifiers of the software installed on this machine.

It reads what the system itself records, and nothing leaves the machine unless
asked:

- Linux: /etc/os-release, then the package database (dpkg, rpm or apk). A
  package identifier is computed from it alone, without any dictionary.
- Windows: the system and its full build number, the updates installed (KB),
  the applications of the "Uninstall" registry keys, and the Store packages.
  An application is only known by its display name: naming it takes the
  dictionary, either a local copy (``--db``, or ``--data`` on the folder of
  ``usi export``) or the public static files (``--online``). Online, each
  question only asks for one file out of 4,096, never for a name.

The output lists every item with its identifier, or says why there is none.
It never contains the machine name or a user name.
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from . import registry as registry_module
from .ident import Usi, UsiError
from .resolve import linux, windows
from .types import normalize

COMPLETE, NO_VERSION, PATTERN, UNRESOLVED, IGNORED = "complete", "no version", "pattern", "unresolved", "not software"
_KB_RE = re.compile(r"\bKB(\d{6,8})\b", re.I)


def _usi(type_: str, namespace, release, name: str, version: str | None, qualifiers: dict | None = None) -> str:
    return str(normalize(Usi(type_, namespace, release, name, version or None, tuple(sorted((qualifiers or {}).items())))))


# ---------------------------------------------------------------- Linux

def os_release(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.startswith("#"):
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def dpkg_status(text: str) -> list[tuple[str, str, str]]:
    """(name, version, architecture) of the installed packages of a dpkg status file."""
    found = []
    for stanza in re.split(r"\n\s*\n", text):
        fields = {}
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t"):
                continue
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        if fields.get("Package") and fields.get("Version") and fields.get("Status", "").endswith(" installed"):
            found.append((fields["Package"], fields["Version"], fields.get("Architecture", "")))
    return found


def apk_installed(text: str) -> list[tuple[str, str, str]]:
    found, current = [], {}
    for line in text.splitlines() + [""]:
        if not line.strip():
            if current.get("P") and current.get("V"):
                found.append((current["P"], current["V"], current.get("A", "")))
            current = {}
        elif len(line) > 2 and line[1] == ":":
            current[line[0]] = line[2:].strip()
    return found


def _linux(registry, items: list[dict], system: dict) -> None:
    path = Path("/etc/os-release")
    info = os_release(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else {}
    ns = registry.namespaces.get(info.get("ID", ""))
    os_name = ns.os_names[0] if ns and ns.os_names else info.get("NAME", "")
    os_version = info.get("VERSION_ID", "")
    system.update({"os": info.get("NAME", ""), "id": info.get("ID", ""), "version": os_version})
    packages: list[tuple[str, str, str, str]] = []
    status = Path("/var/lib/dpkg/status")
    if status.is_file():
        packages += [("dpkg", *p) for p in dpkg_status(status.read_text(encoding="utf-8", errors="replace"))]
    apk = Path("/lib/apk/db/installed")
    if apk.is_file():
        packages += [("apk", *p) for p in apk_installed(apk.read_text(encoding="utf-8", errors="replace"))]
    if shutil.which("rpm") and not packages:
        result = subprocess.run(["rpm", "-qa", "--qf", r"%{NAME}\t%{EPOCHNUM}\t%{VERSION}-%{RELEASE}\t%{ARCH}\n"],
                                capture_output=True, text=True, timeout=300)
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                epoch = parts[1] if parts[1] not in ("", "0", "(none)") else ""
                packages.append(("rpm", parts[0], (epoch + ":" if epoch else "") + parts[2], parts[3]))
    for source, name, version, arch in packages:
        found = linux.resolve(registry, name, version, os_name, os_version)
        if found.cls == linux.CLASS_PUBKEY:
            continue
        usi = found.candidates[0] if len(found.candidates) == 1 else None
        items.append({"usi": usi, "status": COMPLETE if usi and found.basis == "os" else PATTERN if found.candidates else UNRESOLVED,
                      "source": source, "name": name, "version": version, "basis": found.basis,
                      **({"candidates": found.candidates[:20]} if len(found.candidates) > 1 else {})})


# ---------------------------------------------------------------- Windows

def windows_products(values: dict) -> tuple[list[str], str]:
    """Product names to try, best first, and the full version, from the values of
    HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion."""
    build = int(values.get("CurrentBuildNumber") or 0)
    ubr = values.get("UBR")
    product = str(values.get("ProductName") or "")
    release = str(values.get("DisplayVersion") or values.get("ReleaseId") or "").lower()
    if values.get("CurrentMajorVersionNumber") == 10 or build >= 10240:
        version = f"10.0.{build}" + (f".{ubr}" if ubr is not None else "")
        if values.get("InstallationType") == "Server" or "server" in product.lower():
            year = re.search(r"20\d\d", product)
            base = f"windows_server_{year.group(0)}" if year else "windows_server"
            return ([f"{base}_{release}"] if release else []) + [base], version
        base = "windows_11" if build >= 22000 else "windows_10"  # Windows 11 still says "Windows 10" in ProductName
        return ([f"{base}_{release}"] if release else []) + [base], version
    current = str(values.get("CurrentVersion") or "")
    old = {"6.3": "windows_8.1", "6.2": "windows_8", "6.1": "windows_7", "6.0": "windows_vista", "5.1": "windows_xp", "5.2": "windows_xp"}
    return [old.get(current, "windows")], f"{current}.{build}" if build else current


def _registry_values(path: str, view: int = 0) -> dict:
    import winreg

    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | view) as key:
            index = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                out[name] = value
                index += 1
    except OSError:
        pass
    return out


def _uninstall_entries() -> list[dict]:
    import winreg

    path, found, seen = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", [], set()
    places = [(winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY), (winreg.HKEY_CURRENT_USER, 0)]
    for hive, view in places:
        try:
            root = winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    sub = winreg.EnumKey(root, index)
                    with winreg.OpenKey(root, sub) as key:
                        values = {}
                        for name in ("DisplayName", "DisplayVersion", "Publisher", "SystemComponent", "ParentKeyName"):
                            try:
                                values[name] = winreg.QueryValueEx(key, name)[0]
                            except OSError:
                                pass
                except OSError:
                    continue
                name = str(values.get("DisplayName") or "").strip()
                if not name or values.get("SystemComponent") == 1 or values.get("ParentKeyName"):
                    continue
                version = str(values.get("DisplayVersion") or "").strip()
                if (name, version) not in seen:
                    seen.add((name, version))
                    found.append({"name": name, "version": version, "product_code": sub if sub.startswith("{") else None})
    return found


def _powershell(command: str) -> list[str]:
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return []
    try:
        result = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def application(index, name: str, version: str) -> dict:
    """Identifier of an application known by its display name and version."""
    found = windows.analyze(name, version)
    item = {"usi": None, "status": UNRESOLVED, "source": "windows-uninstall", "name": name, "version": version}
    kb = _KB_RE.search(name)
    if found.cls == windows.CLASS_UPDATE and kb:
        return {**item, "usi": f"usi:patch:microsoft:-:KB{kb.group(1)}", "status": COMPLETE, "basis": "update number"}
    if found.cls not in (windows.CLASS_APPLICATION, windows.CLASS_COMPONENT):
        return {**item, "status": IGNORED, "basis": found.cls}
    if index is None:
        return {**item, "basis": "no dictionary given (--db, --data or --online)", "key": found.key}
    product, how, keep = index.lookup(found.key)
    if not product:
        return {**item, "basis": how, "key": found.key}
    rule = index.family(found.key)
    wanted = version or found.name_version
    if rule and rule[1].startswith("="):
        wanted = rule[1][1:]
    elif (rule and rule[1] == "drop") or not keep:
        wanted = None
    try:
        usi = _usi("-", None, None, product, wanted, found.qualifiers)
    except UsiError:
        usi = _usi("-", None, None, product, None, found.qualifiers)
    return {**item, "usi": usi, "status": COMPLETE if wanted else NO_VERSION, "basis": how}


def _windows(index, items: list[dict], system: dict, data=None) -> None:
    values = _registry_values(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
    candidates, version = windows_products(values)
    product = candidates[0]
    if data is not None:  # keep the most precise name the dictionary knows
        product = next((c for c in candidates if data(f"usi:-:-:-:{c}")), candidates[-1])
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64", "x86": "x86"}.get(platform.machine().lower())
    system.update({"os": values.get("ProductName", "Windows"), "edition": values.get("EditionID"), "version": version,
                   "release": values.get("DisplayVersion") or values.get("ReleaseId")})
    items.append({"usi": _usi("-", None, None, product, version, {"arch": arch} if arch else {}), "status": COMPLETE,
                  "source": "windows", "name": str(values.get("ProductName") or "Windows"), "version": version, "basis": "system build"})
    for hotfix in _powershell("Get-HotFix | ForEach-Object { $_.HotFixID }"):
        match = _KB_RE.search(hotfix)
        if match:
            items.append({"usi": f"usi:patch:microsoft:-:KB{match.group(1)}", "status": COMPLETE, "source": "windows-update",
                          "name": hotfix, "version": "", "basis": "update number"})
    for entry in _uninstall_entries():
        items.append(application(index, entry["name"], entry["version"]))
    for line in _powershell("Get-AppxPackage | ForEach-Object { $_.Name + \"`t\" + $_.Version + \"`t\" + $_.PublisherId + \"`t\" + $_.IsFramework }"):
        parts = line.split("\t")
        if len(parts) == 4 and parts[0]:
            try:
                usi = _usi("appx", None, None, parts[0], parts[1], {"publisher": parts[2]} if parts[2] else {})
            except UsiError:
                continue
            items.append({"usi": usi, "status": COMPLETE, "source": "appx", "name": parts[0], "version": parts[1],
                          "basis": "framework package" if parts[3] == "True" else "store package"})


# ---------------------------------------------------------------- output

def scan(index=None, product_exists=None) -> dict:
    """Inventory of this machine. ``index`` names applications (a NameIndex); ``product_exists``
    tells whether the dictionary knows a product identifier (to pick the most precise system name)."""
    registry = registry_module.load()
    items: list[dict] = []
    system = {"platform": platform.system()}
    if os.name == "nt":
        _windows(index, items, system, product_exists)
    elif platform.system() == "Linux":
        _linux(registry, items, system)
    else:
        system["note"] = "this system is not read yet: Linux and Windows only"
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"tool": "usi scan", "format": 1, "date": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "system": system, "counts": counts, "items": items}


def cyclonedx(result: dict) -> dict:
    """The same inventory as a CycloneDX 1.6 SBOM: one component per identified item, the USI as a property."""
    from .purl import to_purl
    from .ident import parse

    registry = registry_module.load()
    components = []
    for number, item in enumerate(result["items"]):
        if not item["usi"]:
            continue
        component = {"type": "operating-system" if item["source"] == "windows" else "application", "bom-ref": f"usi-{number}",
                     "name": item["name"], "properties": [{"name": "usi", "value": item["usi"]}, {"name": "usi:status", "value": item["status"]}]}
        if item.get("version"):
            component["version"] = item["version"]
        try:
            component["purl"] = to_purl(parse(item["usi"]), registry)
        except (UsiError, ValueError):
            pass
        components.append(component)
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"timestamp": result["date"], "tools": {"components": [{"type": "application", "name": "usi scan"}]}},
            "components": components}


def dumps(result: dict, fmt: str = "json") -> str:
    return json.dumps(cyclonedx(result) if fmt == "cyclonedx" else result, ensure_ascii=False, indent=1)
