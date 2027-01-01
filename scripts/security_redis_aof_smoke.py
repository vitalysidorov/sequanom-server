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
    label = "sequanom-aof-smoke-" + secrets.token_hex(8)
    volume, name = label, label + "-redis"
    result = {"image": image, "source": "fresh synthetic volume (not an existing catalog)"}

    def docker(*args, **kwargs):
        return subprocess.run(["docker", *args], capture_output=True, timeout=60, **kwargs)

    (ROOT / "dist").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "dist", prefix="aof-smoke-") as tmp:
        private = Path(tmp) / "generated"
        generate(private)
        env = dict(line.split("=", 1) for line in (private / ".env").read_text().splitlines())
        app, ops = env["SEQUANOM_REDIS_APP_PASSWORD"], env["SEQUANOM_REDIS_OPS_PASSWORD"]

        def cli(user, password, *args):
            if user:
                p = docker("exec", "-i", name, "sh", "-c",
                           'IFS= read -r REDISCLI_AUTH; export REDISCLI_AUTH; user="$1"; shift; exec redis-cli --raw --user "$user" "$@"',
                           "sh", user, *args, input=(password + "\n").encode("ascii"))
            else:
                p = docker("exec", name, "redis-cli", "--raw", *args)
            return (p.stdout + p.stderr).decode("utf-8", "replace").strip()

        def start():
            docker("run", "--rm", "-d", "--name", name, "--network", "none", "--memory", "256m",
                   "--mount", f"type=volume,source={volume},target=/data",
                   "--mount", f"type=bind,source={private / 'redis-users.acl'},target=/etc/redis/users.acl,readonly",
                   image, "redis-server", "--aclfile", "/etc/redis/users.acl", "--save", "",
                   "--appendonly", "yes", "--appendfsync", "always", "--aof-use-rdb-preamble", "no", check=True)
            for _ in range(40):
                if cli("sequanom-ops", ops, "PING") == "PONG":
                    return
                time.sleep(0.25)
            raise RuntimeError("Redis test container not ready")

        def stop():
            docker("stop", name, check=False)

        prefix = "human-snv-sequanom-v1"
        active = "db:" + prefix + ":active"
        generation = "db:" + prefix + ":generation"
        ids = prefix + ":green:variant:ids"
        bucket = prefix + ":green:variant:exact:m:1"
        count = prefix + ":green:variant:count"
        ready = "db:" + prefix + ":green:ready"
        script = """
        redis.call('SET', KEYS[1], 'green')
        redis.call('INCR', KEYS[2])
        redis.call('HSET', KEYS[3], 'synthetic-id', 'evidence')
        redis.call('SADD', KEYS[4], 'synthetic-id')
        redis.call('SET', KEYS[5], '1')
        redis.call('SET', KEYS[6], 'READY')
        return 1
        """
        docker("volume", "create", volume, check=True)
        try:
            start()
            assert cli("sequanom-app", app, "SET", active, "blue") == "OK"
            assert cli("sequanom-app", app, "EVAL", script, "6", active, generation, ids, bucket, count, ready) == "1"
            stop()
            start()
            result.update({
                "active": cli("sequanom-app", app, "GET", active),
                "generation": cli("sequanom-app", app, "GET", generation),
                "idRecord": cli("sequanom-app", app, "HGET", ids, "synthetic-id"),
                "bucketCount": cli("sequanom-app", app, "SCARD", bucket),
                "targetCount": cli("sequanom-app", app, "GET", count),
                "ready": cli("sequanom-app", app, "GET", ready),
                "anonymousDenied": "NOAUTH" in cli(None, None, "PING"),
                "defaultAuthDenied": "WRONGPASS" in cli("default", "invalid", "PING"),
                "appFlushDenied": "NOPERM" in cli("sequanom-app", app, "FLUSHALL"),
            })
            logs = docker("logs", name).stdout.decode("utf-8", "replace")
            result["criticalAofErrors"] = sum("CRITICAL" in line and "AOF" in line for line in logs.splitlines())
            result["aofReplayComplete"] = "DB loaded from append only file" in logs
            result["passed"] = (result["active"] == "green" and result["generation"] == "1"
                                and result["idRecord"] == "evidence" and result["bucketCount"] == "1"
                                and result["targetCount"] == "1" and result["ready"] == "READY"
                                and result["anonymousDenied"] and result["defaultAuthDenied"]
                                and result["appFlushDenied"] and result["criticalAofErrors"] == 0
                                and result["aofReplayComplete"])
        finally:
            stop()
            docker("volume", "rm", volume, check=False)
    return result


def main():
    parser = argparse.ArgumentParser(description='Verify AOF restart with ACL using a new isolated synthetic volume only.')
    parser.add_argument("--image", default="sequanom-redis:local")
    parser.add_argument("--out", type=Path, help="new report path")
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("Report path already exists")
    report = run(args.image)
    print(json.dumps(report, indent=2))
    if args.out:
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
