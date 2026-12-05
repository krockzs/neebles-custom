#!/usr/bin/env python3
"""Authenticate exact Debian package versions; optionally download, never install."""
from argparse import ArgumentParser
from email.parser import Parser
from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess
import tempfile

KEYRING_SHA = "506b815cbb32d9b6066b4a2aa524071e071761e7e7f68c3ac74f3061ba852017"
FINGERPRINTS = (
    "04B54C3CDCA79751B16BC6B5225629DF75B188BD",
    "05AB90340C0C5E797F44A8C8254CF3B5AEC0A8F0",
    "1F89983E0081FDE018F3CC9673A4F27B8DD47936",
    "41587F7DB8C774BCCF131416762F67A0B2C39DE4",
    "4D64FEC119C2029067D6E791F8D2585B8783D481",
    "5E04A1E3223A19A20706E20F9904613D4CCE68C6",
    "A4285295FC7B1A81600062A9605C66F00D6C9793",
    "AC530D520F2F3269F5E98313A48449044AAD5C5D",
    "B8B80B5B623EAB6AD8775C45B7C5D7D6350947F8",
)

def require(condition, message):
    if not condition:
        raise SystemExit("FATAL: " + message)

def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[2] / "build_deps")
    parser.add_argument("--output", type=Path, help="Existing directory for exact authenticated DEBs; absent means verification only")
    parser.add_argument("packages", nargs="+", metavar="PACKAGE=VERSION")
    args = parser.parse_args()
    require(os.geteuid() != 0, "Run as an unprivileged user")
    workspace = args.workspace.absolute()
    require(workspace.resolve() == workspace and workspace.is_dir(), "Unsafe workspace")
    etc = workspace / "apt-etc"
    require(etc.is_dir() and not etc.is_symlink(), "Unsafe apt-etc")
    keyring = etc / "debian-archive-keyring.gpg"
    sources = etc / "sources.list"
    require(keyring.is_file() and not keyring.is_symlink() and sha(keyring) == KEYRING_SHA, "Portable keyring not authenticated")
    require(sources.is_file() and not sources.is_symlink(), "Unsafe sources")
    fingerprints = ",".join(FINGERPRINTS)
    authority = "[arch=amd64 signed-by=" + fingerprints + "]"
    approved = [
        "deb " + authority + " https://deb.debian.org/debian trixie main",
        "deb " + authority + " https://deb.debian.org/debian trixie-updates main",
        "deb " + authority + " https://security.debian.org/debian-security trixie-security main",
    ]
    require(sources.read_text().splitlines() == approved, "Source policy differs from certified Debian suites")
    requests = {}
    for spec in args.packages:
        require("=" in spec, "Exact version is mandatory")
        name, version = spec.split("=", 1)
        require(re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name) and re.fullmatch(r"[A-Za-z0-9.+:~_-]+", version), "Invalid package identity")
        require(name not in requests, "Duplicate package identity")
        requests[name] = version
    output = args.output.absolute() if args.output else None
    if output is not None:
        require(output.is_dir() and output.resolve() == output, "Output must be an existing non-symlink directory")
    with tempfile.TemporaryDirectory(prefix="NEEBLES_ESBIRRO_APT_") as directory:
        root = Path(directory)
        for name in ("empty", "lists/partial", "archives/partial", "logs"):
            (root / name).mkdir(parents=True)
        for name in ("empty.conf", "status", "extended_states"):
            (root / name).touch()
        # Resolve the authority against a private copy of the verified keyring.
        private_keyring = root / "debian-archive-keyring.gpg"
        shutil.copyfile(keyring, private_keyring)
        require(sha(private_keyring) == KEYRING_SHA, "Keyring changed during copy")
        (root / "sources.list").write_text("\n".join(approved).replace("signed-by=" + fingerprints, "signed-by=" + str(private_keyring) + "," + fingerprints) + "\n")
        settings = {
            "Dir::Etc": root, "Dir::Etc::main": root / "empty.conf", "Dir::Etc::parts": root / "empty",
            "Dir::Etc::sourcelist": root / "sources.list", "Dir::Etc::sourceparts": root / "empty",
            "Dir::Etc::preferences": root / "empty.conf", "Dir::Etc::preferencesparts": root / "empty",
            "Dir::Etc::trustedparts": root / "empty", "Dir::Etc::netrc": root / "empty.conf", "Dir::Etc::netrcparts": root / "empty",
            "Dir::State": root, "Dir::State::status": root / "status", "Dir::State::lists": root / "lists",
            "Dir::State::extended_states": root / "extended_states", "Dir::Cache": root,
            "Dir::Cache::archives": root / "archives", "Dir::Cache::pkgcache": "", "Dir::Cache::srcpkgcache": "",
            "Dir::Log": root / "logs", "APT::Architecture": "amd64", "APT::Update::Error-Mode": "any",
            "Acquire::Languages": "none", "Acquire::AllowInsecureRepositories": "false",
            "Acquire::AllowDowngradeToInsecureRepositories": "false", "Acquire::Check-Valid-Until": "true",
            "APT::Get::AllowUnauthenticated": "false",
        }
        config = root / "apt.conf"
        config.write_text("\n".join(key + ' "' + str(value) + '";' for key, value in settings.items()) + '\nAPT::Architectures { "amd64"; };\n')
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(root), "APT_CONFIG": str(config)}
        def apt(*command, cwd=None):
            return subprocess.check_output(command, cwd=cwd, env=env, text=True, stderr=subprocess.STDOUT, timeout=300)
        update = apt("apt-get", "update")
        print(update, end="", flush=True)
        require("deprecated option Dir::Etc::Trusted" not in update, "Deprecated trust authority")
        releases = [path.name for path in (root / "lists").glob("*_InRelease")]
        for suite in ("trixie", "trixie-updates", "trixie-security"):
            require(any(name.endswith("_dists_" + suite + "_InRelease") for name in releases), "Missing authenticated release: " + suite)
        verified = {}
        for name, version in sorted(requests.items()):
            records = [Parser().parsestr(block) for block in apt("apt-cache", "show", name).split("\n\n") if block.strip()]
            choices = {(r["Architecture"], r["SHA256"], int(r["Size"])) for r in records if r.get("Package") == name and r.get("Version") == version and r.get("Architecture") in ("amd64", "all") and r.get("SHA256") and r.get("Size") and r.get("Filename")}
            require(len(choices) == 1, "Absent or ambiguous authenticated identity: " + name + "=" + version)
            architecture, digest, size = choices.pop()
            require(re.fullmatch(r"[0-9a-f]{64}", digest) and size > 0, "Invalid authenticated metadata")
            verified[name] = (version, architecture, digest, size)
            print("AUTHENTICATED: " + " :: ".join((name, version, architecture, digest)), flush=True)
        if output is not None:
            for name, (version, architecture, digest, size) in verified.items():
                destination = root / ("download-" + name)
                destination.mkdir()
                print(apt("apt-get", "download", name + "=" + version, cwd=destination), end="", flush=True)
                files = list(destination.glob("*.deb"))
                require(len(files) == 1, "Unexpected download count")
                package = files[0]
                require(package.is_file() and not package.is_symlink() and package.stat().st_size == size and sha(package) == digest, "Downloaded bytes differ from signed index")
                fields = Parser().parsestr(subprocess.check_output(["dpkg-deb", "--field", str(package)], env=env, text=True))
                require((fields["Package"], fields["Version"], fields["Architecture"]) == (name, version, architecture), "Downloaded package identity differs")
                target = output / package.name
                with tempfile.NamedTemporaryFile(dir=output, prefix=".esbirro-", delete=False) as handle:
                    temporary = Path(handle.name)
                    try:
                        with package.open("rb") as source:
                            shutil.copyfileobj(source, handle)
                        handle.flush()
                        require(sha(temporary) == digest, "Copied bytes differ")
                        os.fchmod(handle.fileno(), 0o644)
                        os.link(temporary, target)  # atomic, never overwrites an existing file
                    finally:
                        temporary.unlink(missing_ok=True)
                print("DOWNLOADED: " + str(target), flush=True)
        print("AUTHENTICATED TOTAL: " + str(len(verified)))

if __name__ == "__main__":
    main()
