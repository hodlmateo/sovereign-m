#!/usr/bin/env python3
"""set-password.py - set or change the M phone app password (staged r4).

The owner runs this himself, on the rig:

    python3 ~/m_hub/m_phone_app/server/set-password.py          set or change the password
    python3 ~/m_hub/m_phone_app/server/set-password.py --check  say whether the password file is ready (never shows it)

What it does:
  - asks for the new password twice with getpass: nothing is shown while you type, nothing is logged,
    and the password is never taken as a command-line argument or an environment variable
  - stores ONLY a salted scrypt hash, in one file (default ~/m_hub/m_phone_secrets/pass.hash, or the path in
    M_PHONE_PASS_FILE), mode 600, in a folder with mode 700 that this script creates if it is missing
  - writes the file atomically (a temp file in the same folder, fsync, then rename), so the server never
    sees a half-written file
  - a running server notices the new file by itself; everyone who was signed in is signed out
It shares its hash format, safety checks and verify code with m_phone_server.py (same folder).
"""
import getpass
import os
import secrets
import stat
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import m_phone_server as srv  # noqa: E402  (same folder; importing it starts nothing)

MIN_LEN, MAX_LEN = 10, srv.MAX_PASSWORD
USAGE = "Usage: python3 set-password.py   (or: python3 set-password.py --check). It takes no other arguments."


def refuse(msg):
    print("REFUSED: " + msg, file=sys.stderr)
    return 1


def password_problem(pw):
    if len(pw) < MIN_LEN:
        return f"Too short: use at least {MIN_LEN} characters (a few words works well)."
    if len(pw) > MAX_LEN:
        return f"Too long: {MAX_LEN} characters at most."
    if any(ord(c) < 32 or ord(c) == 127 for c in pw):
        return "Please use plain typed characters (no control characters)."
    try:
        pw.encode("utf-8")
    except UnicodeEncodeError:
        return "That password has characters that cannot be stored."
    return None


def prepare_folder(d):
    """Create the secrets folder (mode 700) or check the one that is there. Returns an error text or None."""
    if not os.path.lexists(d):
        os.makedirs(d, mode=0o700)
        os.chmod(d, 0o700)
        return None
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode):
        return f"{d} is not a plain folder"
    if st.st_uid != os.getuid():
        return f"{d} is not owned by you"
    if st.st_mode & 0o077:
        return f"{d} is open to other users. Run: chmod 700 {d}   then run this again"
    return None


def write_secret(path, line):
    """Atomic write: temp file (mode 600, same folder) -> fsync -> rename over the real name -> fsync folder."""
    d = path.parent
    tmp = d / (".pass.hash." + secrets.token_hex(6) + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)          # only this run's own temp file
        except OSError:
            pass
        raise
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def check():
    print(f"Password file: {srv.PASS_FILE}")
    rec, why = srv.pass_state()
    if rec:
        print("OK: a usable password file is in place (mode 600, valid hash). Nothing secret was shown.")
        return 0
    print(f"NOT READY: {why}. Run: python3 {Path(__file__).resolve()}")
    return 1


def main(argv, getpass_fn=getpass.getpass, input_fn=input):
    if len(argv) > 1:
        if argv[1:] == ["--check"]:
            return check()
        print(USAGE, file=sys.stderr)      # never echo the arguments: one of them might be a password
        return 2
    if getpass_fn is getpass.getpass and not sys.stdin.isatty():
        return refuse("run this in a terminal, so the password is never shown or piped")
    path = srv.PASS_FILE
    if not path.is_absolute():
        return refuse("M_PHONE_PASS_FILE must be an absolute path")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return refuse(f"{path} is a link or not a plain file")
    bad = prepare_folder(path.parent)
    if bad:
        return refuse(bad)
    if path.exists() and input_fn("A password is already set. Type yes to replace it: ").strip().lower() != "yes":
        print("Nothing changed.")
        return 0
    pw1 = getpass_fn("New password (nothing shows as you type): ")
    problem = password_problem(pw1)
    if problem:
        return refuse(problem)
    pw2 = getpass_fn("Type it again: ")
    if pw1 != pw2:
        return refuse("The two entries did not match. Nothing was saved.")
    line = srv.make_hash_line(pw1)
    rec = srv.parse_hash_line(line)
    if rec is None or not srv.verify_password(pw1, rec):
        return refuse("internal check failed before saving. Nothing was saved.")
    write_secret(path, line)
    again, why = srv.pass_state()
    if again is None or not srv.verify_password(pw1, again):
        return refuse(f"the saved file did not pass the server's own check ({why}).")
    print(f"OK: password saved to {path} (file mode 600, folder mode 700). Only a salted scrypt hash is stored.")
    print("A running app picks it up by itself, and anyone signed in is signed out.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

