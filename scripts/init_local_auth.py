#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "local-auth"
ISSUER = "http://127.0.0.1:18090/realms/sequanom"
TOKEN_URL = ISSUER + "/protocol/openid-connect/token"


def private_write(path, data, mode=0o600):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(data)


AOF_REPLAY_DEFAULT = ("user default reset off ~human-snv-sequanom-v1:* "
                      "~db:human-snv-sequanom-v1:* +multi +exec +discard +select "
                      "+set +hset +sadd +incr +del +pexpireat +zadd +zrem")
OLD_DEFAULT_RULES = {"user default off resetpass -@all resetkeys resetchannels",
                     "user default reset off"}

APP_COMMANDS = ("ping hello auth select echo quit client|setinfo client|setname client|getname "
                "info get set exists incr del pexpire hset hget hexists hmset hmget hgetall sadd smembers "
                "scard scan eval evalsha script|load time zadd zrem zcard zremrangebyscore")
OPS_COMMANDS = "ping hello auth quit client|setinfo info dbsize memory|stats"


def redis_settings(out):
    app_password, ops_password = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    hash_password = lambda password: hashlib.sha256(password.encode("ascii")).hexdigest()
    commands = lambda names: " ".join("+" + name for name in names.split())
    acl_file = out / "redis-users.acl"
    private_write(acl_file,
                  AOF_REPLAY_DEFAULT + "\n" +
                  "user sequanom-app on resetpass #" + hash_password(app_password) +
                  " -@all resetkeys ~human-snv-sequanom-v1:* ~db:human-snv-sequanom-v1:* resetchannels " +
                  commands(APP_COMMANDS) + "\n" +
                  "user sequanom-ops on resetpass #" + hash_password(ops_password) +
                  " -@all resetkeys resetchannels " + commands(OPS_COMMANDS) + "\n", mode=0o644)
    if os.name == "posix":
        acl_file.chmod(0o644)
    return ("SEQUANOM_REDIS_ACL_FILE=./" + acl_file.relative_to(ROOT).as_posix() + "\n" +
            "SEQUANOM_REDIS_APP_PASSWORD=" + app_password + "\n" +
            "SEQUANOM_REDIS_OPS_PASSWORD=" + ops_password + "\n")


def ensure_redis(out=OUT):
    env_file = out / ".env"
    current = env_file.read_text(encoding="utf-8")
    keys = {line.partition("=")[0] for line in current.splitlines()}
    required = {"SEQUANOM_REDIS_ACL_FILE", "SEQUANOM_REDIS_APP_PASSWORD", "SEQUANOM_REDIS_OPS_PASSWORD"}
    if required <= keys:
        acl_file = out / "redis-users.acl"
        if not acl_file.is_file():
            raise ValueError("Redis ACL file is missing; restore existing credentials")
        lines = acl_file.read_text(encoding="utf-8").splitlines()
        if not lines or len(lines) != 3 or not lines[1].startswith("user sequanom-app ") or not lines[2].startswith(
                "user sequanom-ops "):
            raise ValueError("Unrecognized local ACL; preserve and inspect it manually")
        if lines[0] == AOF_REPLAY_DEFAULT:
            return False
        if lines[0] not in OLD_DEFAULT_RULES:
            raise ValueError("Unrecognized default-user ACL rule; do not overwrite custom privileges")
        replacement = acl_file.with_name("redis-users.acl.migration")
        private_write(replacement, "\n".join([AOF_REPLAY_DEFAULT, *lines[1:]]) + "\n", mode=0o644)
        if os.name == "posix":
            replacement.chmod(0o644)
        os.replace(replacement, acl_file)
        return True
    if required & keys or (out / "redis-users.acl").exists():
        raise ValueError("Partial Redis configuration; inspect and restore it rather than overwriting secrets")
    new_values = redis_settings(out)
    replacement = env_file.with_name(".env.redis-migration")
    private_write(replacement, current.rstrip("\n") + "\n" + new_values)
    os.replace(replacement, env_file)
    return True


def generate(out=OUT, include_catalog_admin=False):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    realm = json.loads((ROOT / "auth" / "realm-template.json").read_text(encoding="utf-8"))
    realm["users"] = []
    for role in (("researcher", "catalog-admin") if include_catalog_admin else ("researcher",)):
        client_id = "sequanom-" + role + "-cli"
        secret = secrets.token_urlsafe(48)
        realm["clients"].append({
            "clientId": client_id, "enabled": True,
            "protocol": "openid-connect", "publicClient": False,
            "clientAuthenticatorType": "client-secret", "secret": secret,
            "standardFlowEnabled": False, "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": False, "serviceAccountsEnabled": True,
            "fullScopeAllowed": False, "defaultClientScopes": ["basic", "roles"],
            "optionalClientScopes": [],
            "protocolMappers": [{
                "name": "sequanom-api", "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {"included.custom.audience": "sequanom-api",
                           "access.token.claim": "true", "id.token.claim": "false"}
            }]
        })
        realm["scopeMappings"].append({"client": client_id, "roles": [role]})
        realm["users"].append({
            "username": "service-account-" + client_id, "enabled": True,
            "serviceAccountClientId": client_id, "realmRoles": [role]
        })
        private_write(out / (role + ".json"), json.dumps({
            "token_url": TOKEN_URL, "client_id": client_id, "client_secret": secret
        }, indent=2) + "\n")
    private_write(out / "sequanom-realm.json", json.dumps(realm, indent=2) + "\n")
    admin_user = "local-admin-" + secrets.token_hex(4)
    admin_password = secrets.token_urlsafe(48)
    private_write(out / ".env",
                  "SEQUANOM_KEYCLOAK_ADMIN_USERNAME=" + admin_user + "\n" +
                  "SEQUANOM_KEYCLOAK_ADMIN_PASSWORD=" + admin_password + "\n" +
                  "SEQUANOM_KEYCLOAK_REALM_FILE=./" + (out / "sequanom-realm.json").relative_to(
                      ROOT).as_posix() + "\n" + redis_settings(out))


def main():
    parser = argparse.ArgumentParser(description='Prepare unique, local-only Keycloak realm and credentials without printing secrets.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--include-catalog-admin", action="store_true",
                      help="explicitly create a privileged automation account in a fresh local realm")
    mode.add_argument("--ensure-redis", action="store_true",
                      help="add missing Redis credentials to an existing local setup; does not modify Keycloak")
    args = parser.parse_args()
    try:
        if args.ensure_redis:
            changed = ensure_redis()
            print(
                "Redis credentials/ACL prepared; recreate the stopped Redis container before use." if changed else "Existing Redis credentials kept.")
            return
        generate(include_catalog_admin=args.include_catalog_admin)
    except FileExistsError:
        parser.error("Local auth directory already exists; reuse credentials, do not overwrite a populated realm.")
    except (OSError, ValueError):
        parser.error(
            "Could not initialize private local credentials; inspect the local directory without printing secrets.")
    print("Created private local-auth files under dist/local-auth.")
    print("Start: docker compose --env-file dist/local-auth/.env up -d --build --wait")


if __name__ == "__main__":
    main()
