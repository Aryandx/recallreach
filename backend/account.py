"""
Account administration from the command line.

The escape hatch for the one thing a locally-run application cannot do for
itself: there is no "forgot password" email, so if you cannot get in, something
outside the browser has to let you back in. That something is this.

    python backend/account.py list
    python backend/account.py password you@pharmacy.in
    python backend/account.py unlock   you@pharmacy.in
    python backend/account.py create   you@pharmacy.in
    python backend/account.py sessions you@pharmacy.in

Whoever can run this already has the database file, so it grants nothing that
filesystem access did not already grant. It is not reachable over HTTP and no
route exposes it.
"""

from __future__ import annotations

import getpass
import secrets
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

import auth as auth_mod          # noqa: E402
import migrations                # noqa: E402
import security                  # noqa: E402
import signup as signup_mod      # noqa: E402
from db import db                # noqa: E402


def ready() -> None:
    db.init_schema()
    migrations.apply_pending()


def find(email: str) -> dict | None:
    return db.row("SELECT * FROM app_user WHERE email = ?", (email.strip().lower(),))


def show(user: dict) -> None:
    memberships = db.rows(
        "SELECT p.name, m.role FROM pharmacy_user m "
        "JOIN pharmacy p ON p.id = m.pharmacy_id WHERE m.user_id = ?",
        (str(user["id"]),))
    where = ", ".join(f"{m['name']} ({m['role']})" for m in memberships) or "no pharmacy"
    sessions = db.scalar("SELECT COUNT(*) FROM session WHERE user_id = ?",
                         (str(user["id"]),))
    kind = ("Google only" if user.get("external_id") and not user.get("password_hash")
            else "password" if user.get("password_hash") else "no sign-in method")
    locked, wait = security.is_locked(user["email"])
    print(f"  {user['email']}")
    print(f"      name       {user['name']}")
    print(f"      sign-in    {kind}")
    print(f"      access     {where}")
    print(f"      sessions   {sessions} live")
    print(f"      last login {user.get('last_login') or 'never'}")
    if locked:
        print(f"      LOCKED     for another {security.human_wait(wait)}"
              f"  ->  python backend/account.py unlock {user['email']}")


def cmd_list(_args: list[str]) -> int:
    users = db.rows("SELECT * FROM app_user ORDER BY id")
    if not users:
        print("  no accounts yet - open one from the Create account tab.")
        return 0
    print(f"\n{len(users)} account(s):\n")
    for u in users:
        show(u)
        print()
    return 0


def generate_password() -> str:
    """Four ordinary words. About 51 bits of entropy, and typeable at a counter."""
    return "-".join(secrets.choice(WORDS) for _ in range(4))


def read_new_password(email: str, name: str, auto: bool = False) -> str:
    """
    Prompt twice, or generate one. Never echoes what is typed.

    `auto` skips the prompt entirely. That is what makes this usable from a
    script, and from a terminal with no tty - where getpass would otherwise
    wait forever for input that cannot arrive.
    """
    if auto:
        generated = generate_password()
        print(f"\n  Generated password:  {generated}")
        print("  Write it down now - it is not stored anywhere in readable form.")
        return generated

    print("\n  Leave both blank and press Enter to have one generated for you.")
    while True:
        first = getpass.getpass("  New password: ")
        if not first:
            generated = generate_password()
            print(f"\n  Generated password:  {generated}")
            print("  Write it down now - it is not stored anywhere in readable form.")
            return generated
        problem = signup_mod.password_problem(first, email, name)
        if problem:
            print(f"    {problem}")
            continue
        again = getpass.getpass("  Type it again: ")
        if again != first:
            print("    Those do not match. Try again.")
            continue
        return first


# Ordinary words, because a password someone has to type at a counter should be
# typeable. Four of these is about 51 bits of entropy, which is far stronger
# than anything a person invents.
WORDS = ("amber", "anchor", "basil", "beacon", "cedar", "cobalt", "copper",
         "coral", "cotton", "delta", "ember", "fable", "garnet", "harbor",
         "indigo", "ivory", "jasmine", "juniper", "kettle", "lagoon", "lantern",
         "linen", "marble", "meadow", "nickel", "nutmeg", "opal", "orchid",
         "pepper", "pewter", "quartz", "quince", "ribbon", "saffron", "sable",
         "tamarind", "thistle", "umber", "velvet", "walnut", "willow", "zephyr")


def cmd_password(args: list[str]) -> int:
    if not args:
        print("  usage: python backend/account.py password <email> [--generate]")
        return 1
    user = find(args[0])
    if not user:
        print(f"  no account for {args[0]}")
        print("  existing accounts:")
        for u in db.rows("SELECT email FROM app_user"):
            print(f"    {u['email']}")
        return 1

    new = read_new_password(user["email"], user["name"],
                            auto="--generate" in args or not sys.stdin.isatty())
    db.execute("UPDATE app_user SET password_hash = ? WHERE id = ?",
               (auth_mod.hash_password(new), user["id"]))

    # A password change must end every existing session. Otherwise whoever
    # prompted the reset - the reason you are running this - keeps their access.
    revoked = auth_mod.revoke_all_sessions(user["id"])
    security.clear_lockout(user["email"])
    security.audit("password.reset", user["email"], "cli", "account.py",
                   f"{revoked} session(s) revoked")

    print(f"\n  Password updated for {user['email']}.")
    print(f"  {revoked} existing session(s) signed out, and any lockout cleared.")
    print("  Sign in at http://127.0.0.1:8000")
    return 0


def cmd_unlock(args: list[str]) -> int:
    if not args:
        print("  usage: python backend/account.py unlock <email>")
        return 1
    email = args[0].strip().lower()
    locked, wait = security.is_locked(email)
    security.clear_lockout(email)
    security.audit("lockout.cleared", email, "cli", "account.py")
    if locked:
        print(f"  {email} was locked for another {security.human_wait(wait)}. "
              f"It is now unlocked.")
    else:
        print(f"  {email} was not locked. Failure count reset anyway.")
    return 0


def cmd_create(args: list[str]) -> int:
    if not args:
        print("  usage: python backend/account.py create <email>")
        return 1
    email = args[0].strip().lower()
    if find(email):
        print(f"  {email} already exists. To change its password:")
        print(f"    python backend/account.py password {email}")
        return 1

    name = input("  Full name: ").strip() or email.split("@")[0].title()
    shop = input("  Pharmacy name (blank to join an existing one): ").strip()

    new = read_new_password(email, name, auto="--generate" in args)
    if shop:
        made = signup_mod.signup_new_pharmacy(email, new, name, shop,
                                              input("  City: ").strip())
        print(f"\n  Created {email} as owner of {made['pharmacy_name']}.")
    else:
        rows = db.rows("SELECT id, name FROM pharmacy ORDER BY id")
        if not rows:
            print("  There are no pharmacies yet, so a name is required.")
            return 1
        print("\n  Existing pharmacies:")
        for r in rows:
            print(f"    {r['id']}  {r['name']}")
        pid = int(input("  Join which id? ").strip())
        role = (input("  Role [pharmacist]: ").strip() or "pharmacist")
        uid = auth_mod.create_user(email, new, name)
        auth_mod.grant(uid, pid, role)
        print(f"\n  Created {email} as {role}.")
    security.audit("account.created", email, "cli", "account.py")
    print("  Sign in at http://127.0.0.1:8000")
    return 0


def cmd_sessions(args: list[str]) -> int:
    if not args:
        print("  usage: python backend/account.py sessions <email> [--revoke]")
        return 1
    user = find(args[0])
    if not user:
        print(f"  no account for {args[0]}")
        return 1
    rows = db.rows("SELECT created_at, expires_at FROM session WHERE user_id = ? "
                   "ORDER BY created_at DESC", (str(user["id"]),))
    print(f"\n  {len(rows)} live session(s) for {user['email']}:")
    for r in rows:
        print(f"    started {r['created_at']}   expires {r['expires_at']}")
    if "--revoke" in args:
        n = auth_mod.revoke_all_sessions(user["id"])
        security.audit("sessions.revoked", user["email"], "cli", "account.py")
        print(f"\n  Revoked {n} session(s).")
    elif rows:
        print(f"\n  To end them all: python backend/account.py sessions "
              f"{user['email']} --revoke")
    return 0


COMMANDS = {"list": cmd_list, "password": cmd_password, "unlock": cmd_unlock,
            "create": cmd_create, "sessions": cmd_sessions}


def main(argv: list[str]) -> int:
    ready()
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = COMMANDS.get(argv[0])
    if not cmd:
        print(f"  unknown command {argv[0]!r}. One of: {', '.join(COMMANDS)}")
        return 1
    try:
        return cmd(argv[1:])
    except (KeyboardInterrupt, EOFError):
        print("\n  cancelled - nothing changed.")
        return 1
    except ValueError as exc:
        print(f"  {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
