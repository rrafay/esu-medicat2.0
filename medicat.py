"""Direct ONESIS table-only Medicat job for Python 3.9+ on Linux."""
import argparse
import base64
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime
from email.message import EmailMessage
import getpass
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import smtplib
import sys
import uuid

HERE = Path(__file__).resolve().parent
HOSTKEY = "xAAGvaEn5upUG6VVR6L7Z44YS8serEkPF89RZCTyCoA"


class ValidationError(Exception):
    pass


def secret(name, prompt):
    value = os.environ.get(name)
    if not value and sys.stdin.isatty():
        value = getpass.getpass(prompt)
    if not value:
        raise ValidationError("Missing credential: " + name)
    return value


def sql_file(name):
    return (HERE / name).read_text(encoding="utf-8")


def dict_rows(cursor):
    names = [x[0].lower() for x in cursor.description]
    for values in cursor:
        yield dict(zip(names, values))


def read_rules(connection, vpdi):
    rules = {}
    with connection.cursor() as cursor:
        cursor.execute(sql_file("class_rules.sql"), vpdi=vpdi)
        for row in dict_rows(cursor):
            key = row["rule_id"]
            signature = tuple(row[k] for k in ("levl", "class_code", "from_hours", "to_hours"))
            if key in rules and rules[key]["signature"] != signature:
                raise ValidationError("Conflicting class rule IDs; review shared institution rules")
            rule = rules.setdefault(key, dict(row, signature=signature, attributes=[]))
            if row["attribute_code"] is not None:
                rule["attributes"].append(row["attribute_code"])
    return list(rules.values())


def read_attributes(connection, pidms, vpdi):
    binds = {"p{}".format(i): pidm for i, pidm in enumerate(sorted(set(pidms)))}
    query = sql_file("student_attributes.sql").format(pidm_binds=",".join(":" + k for k in binds))
    binds["vpdi"] = vpdi
    result = defaultdict(list)
    with connection.cursor() as cursor:
        cursor.execute(query, binds)
        for row in dict_rows(cursor):
            result[row["pidm"]].append((row["effective_term"], row["attribute_code"]))
    return result


def class_code(row, rules, attribute_rows):
    """Reproduce supplied class algorithm's main priority tiers; reject ties.

    Sum earned I/T hours through export term; use latest effective attribute set.
    Prefer complete class-level attribute matches, then complete individual rules,
    then rules without attributes. Oracle's unordered ties are not guessed.
    """
    applicable = [r for r in rules if r["levl"] == row["levl"]
                  and r["from_hours"] is not None and r["to_hours"] is not None
                  and r["from_hours"] <= row["earned_hours"] <= r["to_hours"]]
    dated = [(t, a) for t, a in attribute_rows if t is not None and t <= row["term_code"]]
    latest = max((t for t, _ in dated), default=None)
    attrs = Counter(a for t, a in dated if t == latest)
    grouped = defaultdict(list)
    for rule in applicable:
        grouped[rule["class_code"]].extend(rule["attributes"])
    complete = []
    for code, required in grouped.items():
        matched = sum(attrs[a] for a in required)
        if required and all(attrs[a] for a in required) and matched == len(required):
            complete.append((matched, code))
    if complete:
        best = max(n for n, _ in complete)
        codes = {c for n, c in complete if n == best}
    else:
        # Supplied procedural fallback orders complete attributed rules by code.
        full = {r["class_code"] for r in applicable if r["attributes"]
                and all(attrs[a] for a in r["attributes"])}
        if full:
            return min(full)
        codes = {r["class_code"] for r in applicable if not r["attributes"]}
    if len(codes) > 1:
        raise ValidationError("Ambiguous class standing rules; no export published")
    return next(iter(codes), None)


def phone(value, home=False):
    value = value or ""
    if not value or value == "**********":
        return ""
    if home:
        if len(value) > 10:
            return ""
        if not re.fullmatch(r"[0-9]+", value):
            raise ValidationError("Malformed home phone; legacy numeric rule cannot be applied")
        digits = value
    else:
        digits = re.sub(r"[^0-9]", "", value)
        if len(digits) > 15:
            raise ValidationError("Second phone exceeds legacy precision")
    return (digits.lstrip("0") or "0") if digits else ""


def fields(row, code, as_of):
    if any(row[k] is None for k in ("student_id", "bio_pidm", "student_pidm")):
        raise ValidationError("Missing identity, demographics or effective student record")
    if row["sex"] == "*":
        raise ValidationError("Masked sex value detected; authorized data access required")
    if not re.fullmatch(r"[0-9]{6}", row["admit_term"] or ""):
        raise ValidationError("Missing or malformed admission term")
    if row["birth_date"] is None or row["birth_date"].date() > as_of.date():
        raise ValidationError("Missing or future birth date")
    f = [""] * 43
    f[2:7] = [row["student_id"], row["last_name"], row["first_name"], row["middle_initial"], row["sex"]]
    street = row["street"] or ""
    f[7:11] = [street if len(street) <= 40 else "", row["city"], row["state"], row["zip"]]
    f[11], f[13] = phone(row["home_phone"], True), phone(row["second_phone"])
    f[14] = row["birth_date"].strftime("%m/%d/%Y")
    f[15:17] = ["7", "7"]
    f[18:21] = [row["email"], "2", "0"]
    f[32] = {"FR":"1", "SO":"2", "JR":"3", "SR":"4", "GR":"5", "DR":"5"}.get(code, "")
    f[33] = "01/01/" + row["admit_term"][:4]
    f[34] = {"P":"2", "F":"3"}.get(row["full_part"], "1")
    f[35], f[42] = "ESU", as_of.strftime("%m/%d/%Y")
    f = [str(x) if x is not None else "" for x in f]
    limits = {2:20,3:30,4:30,5:1,6:1,7:40,8:60,9:2,10:20,18:50}
    for i, value in enumerate(f):
        if any(c in value for c in "|\r\n\x00"):
            raise ValidationError("Invalid delimiter in field {}".format(i + 1))
        if i in limits and len(value) > limits[i]:
            raise ValidationError("Field {} exceeds legacy width".format(i + 1))
    return f


def export(connection, run_dir, vpdi, min_records=1):
    partial = run_dir / "ESU_MEDICAT.txt.partial"
    final = run_dir / "ESU_MEDICAT.txt"
    seen = set()
    birthdays = set()
    stats = Counter()
    with connection.cursor() as cursor:
        # All SELECTs, including class/attribute queries, share one snapshot.
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SELECT SYSDATE FROM SYS.DUAL")
        as_of = cursor.fetchone()[0]
        rules = read_rules(connection, vpdi)
        cursor.arraysize = 500
        cursor.execute(sql_file("export.sql"), vpdi=vpdi, as_of=as_of)
        names = [x[0].lower() for x in cursor.description]
        with partial.open("x", encoding="utf-8", newline="") as stream:
            while True:
                batch = [dict(zip(names, values)) for values in cursor.fetchmany(500)]
                if not batch:
                    break
                attributes = read_attributes(connection, [r["pidm"] for r in batch], vpdi)
                for row in batch:
                    key = row["student_id"]
                    if key in seen:
                        raise ValidationError("Duplicate student ID, including across terms; resolve term policy")
                    seen.add(key)
                    code = class_code(row, rules, attributes[row["pidm"]])
                    values = fields(row, code, as_of)
                    stream.write("|".join(values).rstrip(" ") + "\r\n")
                    birthdays.add(values[14])
                    stats["records"] += 1
                    for label, i in (("blank_email",18),("blank_home_phone",11),("blank_second_phone",13),("blank_address",7),("blank_class",32)):
                        stats[label] += not bool(values[i])
                logging.info("Validated %d records", stats["records"])
    if stats["records"] < min_records:
        raise ValidationError("Export below configured minimum record count")
    if stats["records"] > 1 and len(birthdays) == 1:
        raise ValidationError("All birth dates are identical; investigate masking or source data")
    partial.rename(final)
    return final, dict(stats)


def verify_host_key(key):
    actual = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
    if key.get_name() != "ssh-rsa" or key.get_bits() != 2048 or not hmac.compare_digest(actual, HOSTKEY):
        raise ValidationError("Medicat SSH host key differs from the original pinned key")


def transfer(password, path=None):
    import paramiko
    class Pinned(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            verify_host_key(key)
    with paramiko.SSHClient() as client:
        client.set_missing_host_key_policy(Pinned())
        client.connect("ftp.medicatconnect.com", port=22,
                       username=os.environ.get("MEDICAT_USER", "1303EStroudsburgFTP"),
                       password=password, look_for_keys=False, allow_agent=False,
                       timeout=30, auth_timeout=30, banner_timeout=30, channel_timeout=30,
                       disabled_algorithms={"keys":["ssh-ed25519","ecdsa-sha2-nistp256",
                                                     "ecdsa-sha2-nistp384","ecdsa-sha2-nistp521"]})
        with client.open_sftp() as sftp:
            sftp.get_channel().settimeout(120)
            if path is None:
                sftp.normalize(".")
                return
            attrs = sftp.put(str(path), "esu_medicat.txt", confirm=True)
            if attrs.st_size != path.stat().st_size:
                raise ValidationError("Remote file size verification failed")


def notify(success, status, log_path):
    msg = EmailMessage()
    msg["From"] = os.environ.get("MEDICAT_MAIL_FROM", "bigiron@esu.edu")
    msg["To"] = os.environ.get("MEDICAT_MAIL_TO", "dailyjobs@esu.edu")
    msg["Subject"] = "Medicat ONESIS job " + ("completed" if success else "FAILED")
    msg.set_content("Stage: {}\nLog: {}\nReview upload state before retrying.\n".format(status, log_path))
    with smtplib.SMTP(os.environ.get("MEDICAT_SMTP_HOST", "tigger.admin.esu.edu"),
                      int(os.environ.get("MEDICAT_SMTP_PORT", "25")), timeout=30) as smtp:
        smtp.send_message(msg)


@contextmanager
def job_lock(path):
    import fcntl
    with path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValidationError("Another ONESIS job is running") from None
        try:
            lock.seek(0); lock.truncate(); lock.write(str(os.getpid())); lock.flush()
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    # Do not unlink: a waiting process could hold the old inode.


def run(args, root):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    folder = root / "runs" / stamp
    folder.mkdir(parents=True)
    log_dir = root / "log"; log_dir.mkdir(exist_ok=True)
    log_path = log_dir / (stamp + ".log")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()], force=True)
    manifest = {"stage":"started", "email_types":["EMP", "UNIV"], "email_priority":"preferred_then_EMP_then_UNIV_then_latest", "mode":args.mode}
    def save(stage):
        manifest["stage"] = stage
        temporary = folder / "status.tmp"
        temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        temporary.replace(folder / "status.json")
    failed = False
    try:
        save("started")
        if args.mode == "check-sftp":
            transfer(secret("MEDICAT_PASSWORD", "Medicat SFTP password: "))
            save("sftp_checked_no_upload")
            logging.info("SFTP login and host key verified; no file uploaded")
            return 0
        import oracledb
        username = os.environ.get("ONESIS_USER")
        if not username and sys.stdin.isatty():
            username = input("ONESIS username: ").strip()
        if not username:
            raise ValidationError("Set ONESIS_USER")
        password = secret("ONESIS_PASSWORD", "ONESIS password: ")
        dsn = oracledb.makedsn(os.environ.get("ONESIS_HOST", "bandb-prod.ec.passhe.edu"),
                              int(os.environ.get("ONESIS_PORT", "8000")),
                              sid=os.environ.get("ONESIS_SID", "PROD"))
        with oracledb.connect(user=username, password=password, dsn=dsn, tcp_connect_timeout=30) as connection:
            connection.call_timeout = 1800000
            logging.info("Connected directly to ONESIS; Oracle %s", connection.version)
            if args.mode == "check-db":
                save("db_connected_no_export")
                return 0
            save("exporting")
            path, stats = export(connection, folder, "003320", args.min_records)
        manifest.update(stats)
        manifest["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        save("export_validated")
        logging.info("Export completed: %d records; %s", stats["records"], path)
        if args.mode == "upload":
            sftp_password = secret("MEDICAT_PASSWORD", "Medicat SFTP password: ")
            save("upload_attempted")
            transfer(sftp_password, path)
            save("upload_confirmed")
            archive = root / "previous"; archive.mkdir(exist_ok=True)
            destination = archive / ("esu_medicat_" + stamp + ".txt")
            path.rename(destination)
            manifest["archive"] = str(destination)
            save("archived")
            logging.info("Upload size confirmed; archived at %s", destination)
    except Exception as error:
        failed = True
        codes = re.findall(r"\b(?:ORA|DPY|DPI)-\d+\b", str(error))
        manifest["error"] = ", ".join(dict.fromkeys(codes)) or type(error).__name__
        save(manifest["stage"])
        logging.error("Job failed (%s); stage=%s", manifest["error"], manifest["stage"])
        if isinstance(error, ValidationError):
            logging.error("%s", error)
        logging.error("Retained files: %s", folder)
        if manifest["stage"] == "upload_attempted":
            logging.error("Upload outcome may be uncertain; inspect the remote file before retrying.")
        elif manifest["stage"] in ("upload_confirmed", "archived"):
            logging.error("Upload was confirmed; do not repeat delivery to resolve this failure.")
        else:
            logging.error("No upload was attempted.")
    if args.notify:
        try:
            notify(not failed, manifest["stage"], log_path)
        except Exception:
            logging.error("Notification failed; consult status.json before any retry")
            return 1 if failed else 2
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("export-only", "upload", "check-db", "check-sftp"):
        modes.add_argument("--" + mode, dest="mode", action="store_const", const=mode)
    parser.add_argument("--notify", action="store_true", help="Email outcome for --upload only")
    parser.add_argument("--min-records", type=int, default=1)
    args = parser.parse_args()
    if args.notify and args.mode != "upload":
        parser.error("--notify is allowed only with --upload; export-only never emails")
    if args.min_records < 1:
        parser.error("--min-records must be positive")
    os.umask(0o077)
    root = Path(os.environ.get("MEDICAT_ROOT", str(HERE / "output"))).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        with job_lock(root / "job.lock"):
            return run(args, root)
    except ValidationError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
