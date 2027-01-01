import gzip
import struct
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load("sequanom_client", "client/sequanom.py")
bootstrap = load("init_local_auth", "scripts/init_local_auth.py")


class ClientAuthTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_bearer_header_and_legacy_request(self):
        with patch.object(client.http.client, "HTTPConnection") as ctor:
            con = ctor.return_value
            con.getresponse.return_value.status = 200
            con.getresponse.return_value.read.return_value = b"{}"
            client.request("http://127.0.0.1:18080", "/api/v1/variants/screen", [], 10, token="abc.def.ghi")
            self.assertEqual(con.request.call_args.kwargs["headers"]["Authorization"], "Bearer abc.def.ghi")
            client.request("http://127.0.0.1:18080", "/api/v1/variants/screen", [], 10)
            self.assertNotIn("Authorization", con.request.call_args.kwargs["headers"])

    def test_screen_upload_preserves_raw_and_gzip_file_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "a.fastq", root / "b.fastq.gz"
            a = b"@a\nACGT\n+\nIIII"
            b = gzip.compress(b"@b\nTGCA\n+\nIIII\n")
            first.write_bytes(a)
            second.write_bytes(b)
            expected = (b"SQF1" + struct.pack(">BQ", 0, len(a)) + a +
                        struct.pack(">BQ", 1, len(b)) + b + b"\xff")
            with patch.object(client.http.client, "HTTPConnection") as ctor:
                con = ctor.return_value
                con.getresponse.return_value.status = 200
                con.getresponse.return_value.read.return_value = b"{}"
                client.request("http://127.0.0.1:18080", "/api/v1/variants/screen?usePresence=false",
                               [first, second], token="abc")
                self.assertEqual(con.request.call_args.args[1], "/api/v1/variants/screen-files?usePresence=false")
                self.assertEqual(b"".join(con.request.call_args.kwargs["body"]), expected)
                self.assertTrue(con.request.call_args.kwargs["encode_chunked"])
            with self.assertRaises(ValueError):
                list(client.framed_chunks([first] * 33))
            with self.assertRaises(ValueError):
                list(client.chunks([first, second]))

    def test_no_insecure_remote_token(self):
        with self.assertRaises(ValueError):
            client.request("http://example.test", "/screen", [], token="abc")
        with self.assertRaises(ValueError):
            client.request("https://user:pass@example.test", "/screen", [], token="abc")
        with self.assertRaises(ValueError):
            client.validate_token("abc\r\nAuthorization: token")

    def test_errors_do_not_echo_response(self):
        with patch.object(client.http.client, "HTTPConnection") as ctor:
            resp = ctor.return_value.getresponse.return_value
            resp.status = 403
            resp.read.return_value = b"private sequence"
            with self.assertRaisesRegex(RuntimeError, "^HTTP 403$"):
                client.request("http://127.0.0.1", "/screen", [], token="abc")
            resp.read.assert_not_called()

    def test_token_env_and_token_file(self):
        with patch.dict(os.environ, {"SEQUANOM_ACCESS_TOKEN": "secret.token"}):
            self.assertEqual(client.load_token(), "secret.token")
            with tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / "token"
                file.write_text("other.token\n")
                self.assertEqual(client.load_token(token_file=file), "other.token")
                with patch.dict(os.environ, {"SEQUANOM_ACCESS_TOKEN_FILE": str(file)}):
                    with self.assertRaises(ValueError):
                        client.load_token()

    def test_credentials_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "credentials.json"
            file.write_text(json.dumps({"token_url": "http://127.0.0.1:18090/token",
                                        "client_id": "service", "client_secret": "example"}))
            with patch.object(client.http.client, "HTTPConnection") as ctor:
                con = ctor.return_value
                resp = con.getresponse.return_value
                resp.status = 200
                resp.read.return_value = b'{"access_token":"abc.def"}'
                self.assertEqual(client.client_credentials(file), "abc.def")
                self.assertEqual(con.request.call_args.kwargs["body"], "grant_type=client_credentials")
                self.assertTrue(con.request.call_args.kwargs["headers"]["Authorization"].startswith("Basic "))
                resp.status = 400
                with self.assertRaisesRegex(RuntimeError, "^Token request failed: HTTP 400$"):
                    client.client_credentials(file)

    def test_device_login_polls_and_hides_sensitive_codes(self):
        challenge = {"device_code": "hidden-device", "user_code": "A1B2-C3D4",
                     "verification_uri": "http://127.0.0.1:18090/realms/sequanom/device",
                     "interval": 1, "expires_in": 120}
        issuer = "http://127.0.0.1:18090/realms/sequanom"
        with patch.object(client, "post_form", side_effect=[
            (200, challenge), (400, {"error": "authorization_pending"}),
            (400, {"error": "slow_down"}), (200, {"access_token": "token-secret"})]) as post:
            with patch.object(client.time, "sleep") as sleep, patch.object(client.sys, "stderr") as stderr:
                self.assertEqual(client.device_login(issuer), "token-secret")
                self.assertEqual([x.args[0] for x in sleep.call_args_list], [1, 1, 6])
                self.assertNotIn("hidden-device", str(stderr.write.call_args_list))
                self.assertNotIn("token-secret", str(stderr.write.call_args_list))
                self.assertIn("A1B2-C3D4", str(stderr.write.call_args_list))
            self.assertEqual(post.call_args_list[-1].args[1]["device_code"], "hidden-device")

    def test_device_login_rejects_foreign_verification_uri(self):
        with patch.object(client, "post_form", return_value=(200, {
            "device_code": "x", "user_code": "y", "verification_uri": "https://other.example/",
            "expires_in": 300})):
            with self.assertRaisesRegex(RuntimeError, "^Invalid device authorization challenge$"):
                client.device_login("https://identity.example/realms/sequanom")

    def test_generated_roles_secrets_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(bootstrap, "ROOT", base):
                (base / "auth").mkdir()
                (base / "auth" / "realm-template.json").write_text(
                    (ROOT / "auth" / "realm-template.json").read_text())
                out = base / "local-auth"
                bootstrap.generate(out, include_catalog_admin=True)
                realm = json.loads((out / "sequanom-realm.json").read_text())
                self.assertEqual({tuple(user["realmRoles"]) for user in realm["users"]},
                                 {("researcher",), ("catalog-admin",)})
                service_clients = [entry for entry in realm["clients"] if not entry["publicClient"]]
                self.assertEqual(len({entry["secret"] for entry in service_clients}), 2)
                device = next(entry for entry in realm["clients"] if entry["publicClient"])
                self.assertEqual(device["attributes"]["oauth2.device.authorization.grant.enabled"], "true")
                self.assertNotIn("secret", device)
                self.assertFalse(device["directAccessGrantsEnabled"])
                self.assertTrue(realm["bruteForceProtected"])
                self.assertEqual(realm["accessTokenLifespan"], 300)
                self.assertTrue(realm["revokeRefreshToken"])
                self.assertEqual(realm["refreshTokenMaxReuse"], 0)
                self.assertEqual(realm["failureFactor"], 5)
                scopes = {entry["client"]: entry["roles"] for entry in realm["scopeMappings"]}
                self.assertEqual(set(scopes["sequanom-cli"]), {"researcher", "catalog-admin"})
                self.assertEqual(set(scopes["sequanom-web"]), {"researcher", "catalog-admin"})
                for entry in realm["clients"]:
                    self.assertFalse(entry["fullScopeAllowed"])
                    self.assertEqual(entry["optionalClientScopes"], [])
                self.assertEqual(scopes["sequanom-catalog-admin-cli"], ["catalog-admin"])
                self.assertEqual(scopes["sequanom-researcher-cli"], ["researcher"])
                for entry in service_clients:
                    self.assertFalse(entry["directAccessGrantsEnabled"])
                    self.assertFalse(entry["standardFlowEnabled"])
                    self.assertTrue(entry["serviceAccountsEnabled"])
                with self.assertRaises(FileExistsError):
                    bootstrap.generate(out)

    def test_default_no_admin_service_account_and_redis_acl(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(bootstrap, "ROOT", base):
                (base / "auth").mkdir()
                (base / "auth" / "realm-template.json").write_text(
                    (ROOT / "auth" / "realm-template.json").read_text())
                out = base / "local-auth"
                bootstrap.generate(out)
                self.assertFalse((out / "catalog-admin.json").exists())
                realm = json.loads((out / "sequanom-realm.json").read_text())
                self.assertEqual(len(realm["users"]), 1)
                self.assertEqual(realm["users"][0]["realmRoles"], ["researcher"])
                env = dict(line.split("=", 1) for line in (out / ".env").read_text().splitlines())
                app_pw = env["SEQUANOM_REDIS_APP_PASSWORD"]
                ops_pw = env["SEQUANOM_REDIS_OPS_PASSWORD"]
                self.assertNotEqual(app_pw, ops_pw)
                acl = (out / "redis-users.acl").read_text()
                self.assertNotIn(app_pw, acl)
                self.assertNotIn(ops_pw, acl)
                self.assertEqual(acl.splitlines()[0], bootstrap.AOF_REPLAY_DEFAULT)
                self.assertIn(hashlib.sha256(app_pw.encode()).hexdigest(), acl)
                self.assertIn(hashlib.sha256(ops_pw.encode()).hexdigest(), acl)
                app, ops = acl.splitlines()[1:]
                self.assertIn("~human-snv-sequanom-v1:*", app)
                self.assertIn("~db:human-snv-sequanom-v1:*", app)
                self.assertIn("+evalsha", app)
                self.assertIn("+zremrangebyscore", app)
                self.assertNotIn("~*", app)
                for command in ["+flushall", "+config", "+acl", "+@all", "+get", "+set"]:
                    self.assertNotIn(command, ops)
                self.assertFalse(bootstrap.ensure_redis(out))

    def test_migrate_existing_local_redis_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "local-auth"
            out.mkdir()
            existing_realm = out / "sequanom-realm.json"
            existing_realm.write_text('{"existing":true}')
            env = out / ".env"
            env.write_text("SEQUANOM_KEYCLOAK_ADMIN_USERNAME=existing\n")
            with patch.object(bootstrap, "ROOT", base):
                self.assertTrue(bootstrap.ensure_redis(out))
                migrated = env.read_text()
                self.assertIn("SEQUANOM_KEYCLOAK_ADMIN_USERNAME=existing", migrated)
                self.assertIn("SEQUANOM_REDIS_ACL_FILE=", migrated)
                self.assertEqual(existing_realm.read_text(), '{"existing":true}')
                self.assertFalse(bootstrap.ensure_redis(out))
                self.assertEqual(migrated, env.read_text())

    def test_existing_acl_replay_migration_preserves_credentials_and_other_users(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "existing"
            with patch.object(bootstrap, "ROOT", base):
                (base / "auth").mkdir()
                (base / "auth" / "realm-template.json").write_text(
                    (ROOT / "auth" / "realm-template.json").read_text())
                bootstrap.generate(out)
                env = (out / ".env").read_bytes()
                acl_file = out / "redis-users.acl"
                original = acl_file.read_text().splitlines()
                acl_file.write_text("\n".join(["user default reset off", *original[1:]]) + "\n")
                self.assertTrue(bootstrap.ensure_redis(out))
                self.assertEqual(acl_file.read_text().splitlines(), original)
                self.assertEqual((out / ".env").read_bytes(), env)
                self.assertFalse(bootstrap.ensure_redis(out))
                acl_file.write_text("\n".join(["user default on nopass +@all", *original[1:]]) + "\n")
                custom = acl_file.read_bytes()
                with self.assertRaises(ValueError):
                    bootstrap.ensure_redis(out)
                self.assertEqual(acl_file.read_bytes(), custom)


if __name__ == "__main__":
    unittest.main()
