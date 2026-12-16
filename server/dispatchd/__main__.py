"""Command line: python -m dispatchd <command>."""

from __future__ import annotations

import argparse
import sys

from dispatchd import i18n
from dispatchd.config import Config
from dispatchd.store import Store


def _store(config: Config) -> Store:
    config.data.mkdir(parents=True, exist_ok=True)
    return Store(config.db_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dispatchd")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8790)
    add = sub.add_parser("add-person", help="create a person")
    add.add_argument("--kz", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--admin", action="store_true")
    inv = sub.add_parser("invite", help="print a one-time sign-in link")
    inv.add_argument("--kz", required=True)
    rev = sub.add_parser("revoke-device", help="revoke one device or all devices of a person")
    who = rev.add_mutually_exclusive_group(required=True)
    who.add_argument("--id", type=int)
    who.add_argument("--kz")
    sc = sub.add_parser("set-scope", help="which sessions of a person count: 'all' or path fragments, comma-separated")
    sc.add_argument("--kz", required=True)
    sc.add_argument("--scope", required=True)
    it = sub.add_parser("set-intake", help="start questions (private/company, project, alone/with others) on or off")
    it.add_argument("--kz", required=True)
    it.add_argument("--on", choices=["on", "off"], required=True)
    ls = sub.add_parser("set-leitstand", help="offer the Leitstand setup (local view, skill leitstand-einrichten) on or off")
    ls.add_argument("--kz", required=True)
    ls.add_argument("--on", choices=["on", "off"], required=True)
    sub.add_parser("persons", help="list persons")
    sub.add_parser("connect-info", help="print what an organization owner enters in claude.ai")
    demo = sub.add_parser("demo-repo", help="create a local demo repository with sample projects (for trials)")
    demo.add_argument("--path", default=None)
    sub.add_parser("check", help="self-check: database, secret key, repository")
    sub.add_parser("backup", help="write a backup archive to <data>/backups and keep the newest 14")
    sub.add_parser("restore-test", help="restore the newest backup into an empty folder and verify it")
    args = parser.parse_args(argv)

    config = Config.from_env()
    i18n.use(config.lang)
    if args.cmd == "serve":
        import uvicorn

        from dispatchd.app import build_app

        # access_log off: paths carry one-time secrets (/join/<token>, /consent?tx=)
        uvicorn.run(build_app(config), host=args.host, port=args.port, access_log=False,
                    proxy_headers=False, server_header=False)
        return 0

    if args.cmd == "connect-info":
        import json

        from dispatchd import plugin_pack
        print(f"Connector (claude.ai > Organization settings > Connectors > Add > Custom): {config.mcp_url}")
        print(f"Connector name: {config.brand_name}")
        print("Managed settings (claude.ai > Organization settings > Claude Code > Managed settings):")
        print(json.dumps(plugin_pack.managed_settings(config), indent=2))
        return 0
    if args.cmd == "demo-repo":
        from dispatchd.demo import make_demo_repo
        print(make_demo_repo(args.path or str(config.data / "demo-origin.git")))
        return 0

    if args.cmd == "backup":
        from dispatchd.backup import backup
        print(backup(config).name)
        return 0
    if args.cmd == "restore-test":
        import json

        from dispatchd.backup import restore_test
        r = restore_test(config)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["ok"] else 1

    store = _store(config)
    if args.cmd == "check":
        from dispatchd.kurator import GitError, Repo
        config.secret_key()
        print(f"database: ok (schema {store.schema_version()}), persons: {len(store.persons())}")
        if not config.repo_remote:
            print("repository: not configured (DISPATCHD_REPO_REMOTE)")
            return 1
        repo = Repo(str(config.data / "repo"), config.repo_remote)
        try:
            repo.ensure()
            repo.sync()
            print(f"repository: ok, {len(repo.projects())} projects")
        except GitError as e:
            print(f"repository: FAILED ({e})")
            return 1
        return 0
    if args.cmd == "persons":
        for r in store.persons():
            print(f"{r['kz']}  {r['name']}  {r['role']}  scope={r['scope'] or config.scope}  "
                  f"intake={'on' if r['intake'] else 'off'}  leitstand={'on' if r['leitstand'] else 'off'}")
        return 0
    if args.cmd == "set-intake":
        person = store.person_by_kz(args.kz)
        if person is None:
            print(f"no person {args.kz}", file=sys.stderr)
            return 1
        store.set_person_intake(person["id"], args.on == "on")
        store.audit("cli", "person.intake", f"person:{person['id']}", args.on)
        print(f"{person['kz']}: intake={args.on}")
        return 0
    if args.cmd == "set-leitstand":
        person = store.person_by_kz(args.kz)
        if person is None:
            print(f"no person {args.kz}", file=sys.stderr)
            return 1
        store.set_person_leitstand(person["id"], args.on == "on")
        store.audit("cli", "person.leitstand", f"person:{person['id']}", args.on)
        print(f"{person['kz']}: leitstand={args.on}")
        return 0
    if args.cmd == "set-scope":
        person = store.person_by_kz(args.kz)
        if person is None:
            print(f"no person {args.kz}", file=sys.stderr)
            return 1
        store.set_person_scope(person["id"], args.scope.strip())
        store.audit("cli", "person.scope", f"person:{person['id']}", "ok")
        print(f"{person['kz']}: scope={args.scope.strip()}")
        return 0
    if args.cmd == "add-person":
        person_id = store.add_person(args.kz, args.name, "admin" if args.admin else "member")
        store.audit("cli", "person.add", f"person:{person_id}", "ok")
        print(f"person {args.kz.upper()} created (id {person_id})")
    elif args.cmd == "invite":
        person = store.person_by_kz(args.kz)
        if person is None or not person["active"]:
            print(f"no active person {args.kz}", file=sys.stderr)
            return 1
        token = store.create_invite(person["id"])
        store.audit("cli", "invite.create", f"person:{person['id']}", "ok")
        print(f"{config.base_url}/join/{token}")
    elif args.cmd == "revoke-device":
        if args.id is not None:
            ids = [args.id]
        else:
            person = store.person_by_kz(args.kz)
            if person is None:
                print(f"no person {args.kz}", file=sys.stderr)
                return 1
            ids = [d["id"] for d in store.devices(person["id"]) if d["revoked_at"] is None]
        for device_id in ids:
            done = store.revoke_device(device_id)
            store.audit("cli", "device.revoke", f"device:{device_id}", "ok" if done else "noop")
            print(f"device {device_id}: {'revoked' if done else 'not active'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
