"""Interactive, local-only, first-run setup. Never accept bot secrets on the command line."""
import getpass
import json
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from common import HOME, ROOT, ensure, save


def project(raw):
    if not raw or raw.startswith(("\\", "/")):
        raise ValueError("Please use an absolute path on a local drive.")
    p = Path(raw)
    if not p.is_absolute() or not p.is_dir() or p.resolve() != p or p == Path(p.anchor):
        raise ValueError("Select an existing project folder, not a drive or a link.")
    for reserved in (ROOT.parent, HOME):
        if p.is_relative_to(reserved) or reserved.is_relative_to(p):
            raise ValueError("Keep the project separate from FieldLink and its private data.")
    return str(p)


def main():
    import win32crypt
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Use an interactive Windows terminal.")
    ensure()
    bound = HOME / "qq.bound"
    if bound.exists():
        raise SystemExit("Already bound. Stop reception before changing the local binding.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    workspace = project(input("项目绝对路径 > ").strip().strip('"'))
    app_id = input("机器人 AppID > ").strip()
    owner = getpass.getpass("本人在此机器人的 C2C 用户标识（非 QQ 号） > ").strip()
    secret = getpass.getpass("机器人 AppSecret > ").strip()
    if not app_id or not owner or not owner.isascii() or not secret:
        raise SystemExit("Binding incomplete.")
    data = json.dumps(dict(app_id=app_id, owner=owner, client_secret=secret)).encode()
    sealed = win32crypt.CryptProtectData(data, "FieldLink", b"FieldLink-R7", None, None, 1)
    if win32crypt.CryptUnprotectData(sealed, b"FieldLink-R7", None, None, 1)[1] != data:
        raise SystemExit("Unable to verify the encrypted binding.")
    (HOME / "shared").mkdir(exist_ok=True)
    if not (HOME / "projects.json").exists():
        save(HOME / "projects.json", [workspace])
    with bound.open("xb") as f:
        f.write(sealed)
    print("本地绑定已保存。未连接 QQ。请在启动面板后核对所选项目。")


if __name__ == "__main__":
    main()
