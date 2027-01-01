#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from init_local_auth import ROOT, generate


def run(image):
    name = "sequanom-acl-check-" + secrets.token_hex(4)
    results = []
    (ROOT / "dist").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "dist", prefix="acl-check-") as tmp:
        private = Path(tmp) / "generated"
        generate(private)
        env = dict(line.split("=", 1) for line in (private / ".env").read_text().splitlines())
        app, ops = env["SEQUANOM_REDIS_APP_PASSWORD"], env["SEQUANOM_REDIS_OPS_PASSWORD"]
        started = subprocess.run(
            ["docker", "run", "--rm", "-d", "--name", name, "--network", "none", "--memory", "256m",
             "--mount", f"type=bind,source={private / 'redis-users.acl'},target=/etc/redis/users.acl,readonly",
             image, "redis-server", "--aclfile", "/etc/redis/users.acl", "--save", "", "--maxmemory", "64mb"],
            capture_output=True)
        if started.returncode:
            raise RuntimeError("Could not start isolated Redis ACL test container")

        def command(user, password, *args):
            if user:
                process = subprocess.run(
                    ["docker", "exec", "-i", name, "sh", "-c",
                     'IFS= read -r REDISCLI_AUTH; export REDISCLI_AUTH; user="$1"; shift; exec redis-cli --raw --user "$user" "$@"',
                     "sh", user, *args], input=(password + "\n").encode("ascii"), capture_output=True, timeout=30)
            else:
                process = subprocess.run(["docker", "exec", name, "redis-cli", "--raw", *args],
                                         capture_output=True, timeout=30)
            return (process.stdout + process.stderr).decode("utf-8", "replace")

        def check(label, expected, user, password, *args):
            result = command(user, password, *args)
            passed = expected in result
            results.append({"name": label, "passed": passed})
            print(label + ": " + ("PASS" if passed else "FAIL"), flush=True)

        try:
            for _ in range(20):
                if command("sequanom-ops", ops, "PING").strip() == "PONG":
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("Redis ACL ops health check did not become ready")
            key = "human-snv-sequanom-v1:test"
            hash_key = "db:human-snv-sequanom-v1:hash"
            lease = "human-snv-sequanom-v1:principal:test"
            check("unauthenticated", "NOAUTH", None, None, "PING")
            check("wrong password", "WRONGPASS", "sequanom-app", "not-the-secret", "PING")
            check("app ping", "PONG", "sequanom-app", app, "PING")
            check("app set allowed prefix", "OK", "sequanom-app", app, "SET", key, "value")
            check("app get allowed prefix", "value", "sequanom-app", app, "GET", key)
            check("app outside prefix denied", "NOPERM", "sequanom-app", app, "SET", "outside:test", "value")
            check("app config denied", "NOPERM", "sequanom-app", app, "CONFIG", "GET", "maxmemory")
            check("app flush denied", "NOPERM", "sequanom-app", app, "FLUSHALL")
            check("app ACL denied", "NOPERM", "sequanom-app", app, "ACL", "LIST")
            check("app Lua allowed", "value", "sequanom-app", app, "EVAL", "return redis.call('GET',KEYS[1])", "1", key)
            check("app Lua namespace denied", "NOPERM", "sequanom-app", app, "EVAL", "return redis.call('GET',KEYS[1])",
                  "1", "outside:test")
            check("app Lua command denied", "ERR", "sequanom-app", app, "EVAL",
                  "return redis.call('CONFIG','GET','maxmemory')", "0")
            check("app hash allowed", "1", "sequanom-app", app, "HSET", hash_key, "generation", "1")
            check("app hget allowed", "1", "sequanom-app", app, "HGET", hash_key, "generation")
            check("app hexists allowed", "1", "sequanom-app", app, "HEXISTS", hash_key, "generation")
            check("app scan allowed", key, "sequanom-app", app, "SCAN", "0", "MATCH", "human-snv-sequanom-v1:*")
            check("app lease zset allowed", "1", "sequanom-app", app, "ZADD", lease, "1", "lease")
            check("app lease zcard allowed", "1", "sequanom-app", app, "ZCARD", lease)
            check("ops ping", "PONG", "sequanom-ops", ops, "PING")
            check("ops info", "redis_version:", "sequanom-ops", ops, "INFO", "server")
            check("ops dbsize", "3", "sequanom-ops", ops, "DBSIZE")
            check("ops get denied", "NOPERM", "sequanom-ops", ops, "GET", key)
            check("ops set denied", "NOPERM", "sequanom-ops", ops, "SET", key, "x")
            check("ops scan denied", "NOPERM", "sequanom-ops", ops, "SCAN", "0")
            version = subprocess.run(["docker", "exec", name, "redis-server", "--version"], capture_output=True,
                                     check=True, text=True, timeout=30).stdout.strip()
            identity = subprocess.run(["docker", "image", "inspect", image, "--format", "{{.Id}}"], capture_output=True,
                                      check=True, text=True, timeout=30).stdout.strip()
        finally:
            subprocess.run(["docker", "stop", name], capture_output=True, check=False, timeout=30)
    return {"image": image, "imageId": identity, "redisVersion": version, "tests": results,
            "passed": sum(test["passed"] for test in results), "total": len(results)}


def main():
    parser = argparse.ArgumentParser(description='Exercise the local Redis ACL in a temporary no-port, no-network container.')
    parser.add_argument("--image", default="sequanom-redis:local")
    parser.add_argument("--out", type=Path, help="new JSON report path")
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("Report path already exists")
    report = run(args.image)
    if args.out:
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
    print(f"{report['passed']}/{report['total']} checks passed")
    if report["passed"] != report["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
