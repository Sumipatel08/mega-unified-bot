import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from megabot.bot import MegaRenamerBot, build_application
from megabot.client import MegaClient, MegaError
from megabot.crypto import a32_to_b64, encrypt_attr, encrypt_key, b64url_encode
from megabot.manager import Manager, MANAGER_COMMANDS, MissingSession
from megabot import manager_service as ms

from test_megabot_handlers import OWNER, run


def update(owner=OWNER, chat_type="private", args=None, message_text=""):
    msg = SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())), delete=AsyncMock(), text=message_text)
    chat = SimpleNamespace(type=chat_type, send_message=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=owner), effective_chat=chat,
        message=msg, effective_message=msg, callback_query=None,
    ), SimpleNamespace(args=args or [])


def test_single_application_registers_both_command_sets():
    async def check(store):
        app = build_application("1234:synthetic", store, OWNER)
        commands = [name for handler in app.handlers[0] for name in getattr(handler, "commands", ())]
        assert commands.count("prefix") == commands.count("rename") == 1
        assert set(MANAGER_COMMANDS) <= set(commands)
        assert len(app.handlers) == 1
        await app.post_shutdown(app)
    run(check)


def test_managed_account_reuses_owner_session_and_preserves_settings():
    async def check(store):
        owner_session = SimpleNamespace(sid="existing", master_key=[1, 2, 3, 4], user_handle="owner")
        await store.save_session(OWNER, "owner@example.invalid", owner_session)
        await store.db.mega_accounts.insert_one({
            "email": "owner@example.invalid", "id": "keep-this", "password_enc": "legacy", "save_folder": "keep-folder",
        })
        bot = MegaRenamerBot(store, OWNER)
        bot.authenticate = AsyncMock()
        try:
            manager = Manager(bot)
            req, ctx = update(args=["OWNER@example.invalid", "unused"])
            await manager.guard(manager.cmd_addaccount)(req, ctx)
            req.message.delete.assert_awaited_once()
            bot.authenticate.assert_not_awaited()
            row = await store.db.mega_accounts.find_one({"email": "owner@example.invalid"})
            assert row["id"] == "keep-this" and row["save_folder"] == "keep-folder"
            assert "password_enc" not in row and "session" not in row
            assert (await manager.account_client(row)).sid == "existing"
        finally:
            await bot.http.aclose()
    run(check)


def test_manager_requires_owner_private_chat_and_blocks_same_account_overlap():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        try:
            manager = Manager(bot)
            bot.get_client = AsyncMock()
            running = asyncio.Event()
            release = asyncio.Event()

            async def op(req, ctx):
                running.set()
                await release.wait()
            guarded = manager.guard(op)
            for uid, kind in [(OWNER + 1, "private"), (OWNER, "group")]:
                req, ctx = update(owner=uid, chat_type=kind)
                await guarded(req, ctx)
                req.message.reply_text.assert_awaited_once()
            assert not running.is_set()

            await store.update_user(OWNER + 1, email="owner@example.invalid", session="present", prefix="New")
            await store.db.mega_accounts.insert_one({"email": "owner@example.invalid"})
            req, ctx = update()
            job = asyncio.create_task(guarded(req, ctx))
            await asyncio.wait_for(running.wait(), 1)
            second, ctx = update(owner=OWNER + 1)
            await bot.rename(second, ctx)
            assert "already running" in second.effective_chat.send_message.call_args.args[0]
            bot.get_client.assert_not_awaited()
            release.set()
            await job
            assert not bot.busy_accounts
        finally:
            await bot.http.aclose()
    run(check)


def test_manager_session_expiry_does_not_login_again():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        try:
            manager = Manager(bot)
            session = SimpleNamespace(sid="old", master_key=[1, 2, 3, 4], user_handle="owner")
            row = {"id": "one", "email": "owner@example.invalid", "session": store.encode_session(session)}
            await store.db.mega_accounts.insert_one(dict(row))

            def expired(m):
                raise MegaError(-15)

            with pytest.raises(MegaError, match="Session expired"):
                await manager.run(row, expired)
            row = await store.db.mega_accounts.find_one({"id": "one"})
            assert "session" not in row
            with pytest.raises(MissingSession):
                await manager.run(row, expired)
        finally:
            await bot.http.aclose()
    run(check)


def test_file_link_import_uses_bounded_transport_and_saved_session():
    async def check(store):
        key = [1, 2, 3, 4, 5, 6, 7, 8]
        name_key = [key[i] ^ key[i + 4] for i in range(4)]
        calls = []

        def respond(req):
            cmd, = json.loads(req.content)
            calls.append(cmd)
            assert req.url.params.get("sid") == "saved"
            if cmd["a"] == "g":
                return httpx.Response(200, json=[{"s": 17, "at": b64url_encode(encrypt_attr({"n": "sample.txt"}, name_key))}])
            if cmd["a"] == "p":
                assert cmd["t"] == "DEST"
                assert cmd["n"][0]["ph"] == "ABCDEFGH"
                return httpx.Response(200, json=[{"f": [{"p": "DEST", "h": "NEW"}]}])
            raise AssertionError(cmd["a"])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            session = MegaClient(http, "saved", [11, 12, 13, 14], "owner")
            url = f"https://mega.nz/file/ABCDEFGH#{a32_to_b64(key)}"
            info = await ms.run(session, ms.link_info, url)
            assert info["name"] == "sample.txt"
            assert await ms.run(session, ms.import_link, url, "DEST", info) == "NEW"
        assert [c["a"] for c in calls] == ["g", "p"]
    run(check)


def test_public_folder_read_omits_session_and_backs_off_on_rate_limit():
    async def flow():
        calls = []

        def respond(req):
            calls.append(req)
            assert req.url.params.get("sid") is None
            assert req.url.params["n"] == "ABCDEFGH"
            return httpx.Response(429)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            session = MegaClient(http, "saved", [11, 12, 13, 14], "owner")
            url = f"https://mega.nz/folder/ABCDEFGH#{a32_to_b64([1, 2, 3, 4])}"
            with pytest.raises(MegaError, match="Rate limited"):
                await ms.run(session, ms.public_folder_nodes, url)
        assert len(calls) == 1
    asyncio.run(flow())


def test_renameactive_uses_selected_session():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        try:
            key = [1, 2, 3, 4]
            for handle in ("first", "selected"):
                session = SimpleNamespace(sid=handle, master_key=key, user_handle="owner")
                await store.db.mega_accounts.insert_one({
                    "id": handle, "email": f"{handle}@example.invalid", "session": store.encode_session(session),
                })
            await store.update_user(OWNER, prefix="New prefix")
            manager = Manager(bot)
            await manager.set_state(active_account_id="selected")
            actual_sessions = []

            async def rename(req, ctx, user, tg, *, get_client, expire_session):
                actual_sessions.append((await get_client()).sid)
                assert user["prefix"] == "New prefix"
                await expire_session()

            req, ctx = update()
            with patch.object(bot, "run_rename", new=rename):
                await manager.guard(manager.cmd_renameactive)(req, ctx)
            assert actual_sessions == ["selected"]
            assert "session" not in await store.db.mega_accounts.find_one({"id": "selected"})
            assert "session" in await store.db.mega_accounts.find_one({"id": "first"})
        finally:
            await bot.http.aclose()
    run(check)


def test_public_folder_import_reuses_listing_and_encrypts_for_destination():
    async def flow():
        share_key = [9, 10, 11, 12]
        node_key = [5, 6, 7, 8]
        master_key = [1, 2, 3, 4]
        public_handle = "ABCDEFGH"
        dest_handle = "SAVETO12"
        calls = []

        def respond(req):
            cmd, = json.loads(req.content)
            calls.append(cmd["a"])
            if cmd["a"] == "f" and "n" in req.url.params:
                assert req.url.params["n"] == public_handle
                assert "sid" not in req.url.params
                return httpx.Response(200, json=[{"f": [
                    {"t": 1, "h": "FOLDER01", "p": "", "k": f"{public_handle}:{a32_to_b64(encrypt_key(node_key, share_key))}",
                     "a": b64url_encode(encrypt_attr({"n": "Example folder"}, node_key))}
                ]}])
            if cmd["a"] == "f":
                return httpx.Response(200, json=[{"f": [{"h": dest_handle, "t": 2}]}])
            assert cmd["a"] == "p" and cmd["t"] == dest_handle
            assert req.url.params["sid"] == "saved"
            assert cmd["n"][0]["k"] == a32_to_b64(encrypt_key(node_key, master_key))
            return httpx.Response(200, json=[{"f": [{"h": "NEW", "p": dest_handle}]}])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            session = MegaClient(http, "saved", master_key, "owner")
            url = f"https://mega.nz/folder/{public_handle}#{a32_to_b64(share_key)}"
            nodes = await ms.run(session, ms.public_folder_nodes, url)
            assert ms.folder_info(nodes)["name"] == "Example folder"
            assert await ms.run(session, ms.import_folder_link, url, dest_handle, nodes) == "NEW"
        assert calls == ["f", "p"]
    asyncio.run(flow())


@pytest.mark.parametrize("padding", [b"", b"x" * 11])
def test_signup_challenge_and_key_derivation(padding):
    import hashlib
    from megabot.crypto import b64_to_a32, b64url_decode, a32_to_bytes, decrypt_key, encrypt_key, bytes_to_a32

    async def flow():
        calls = []
        chosen = {}

        async def request(commands):
            cmd, = commands
            calls.append(cmd)
            if cmd["a"] == "up":
                chosen["up"] = cmd
                return ["USER"]
            if cmd["a"] == "us":
                assert cmd["user"] == "USER"
                # The server returns the signup master key encrypted by the ephemeral key.
                ek = chosen["ek"]
                mk = decrypt_key(b64_to_a32(chosen["up"]["k"]), ek)
                challenge = bytes_to_a32(b"temporary-check!")
                tsid = a32_to_bytes(challenge) + padding + a32_to_bytes(encrypt_key(challenge, mk))
                return [{"k": chosen["up"]["k"], "tsid": b64url_encode(tsid)}]
            if cmd["a"] == "ug":
                assert client.sid
                return [{"u": "USER"}]
            assert cmd["a"] == "uc2"
            return [0]

        client = MegaClient(None)
        client.request = request
        values = [bytes.fromhex("01" * 16), bytes.fromhex("02" * 16), bytes.fromhex("03" * 16), bytes.fromhex("04" * 16)]
        chosen["ek"] = bytes_to_a32(values[1])
        with patch("megabot.manager_service.os.urandom", side_effect=values):
            await ms.begin_signup(client, "owner@example.invalid", "example-password", "owner")

        assert [c["a"] for c in calls] == ["up", "us", "ug", "uc2"]
        uc2 = calls[-1]
        assert b64url_decode(uc2["m"]) == b"owner@example.invalid"
        crv = b64url_decode(uc2["crv"])
        salt = hashlib.sha256(b"mega.nz".ljust(200, b"P") + crv).digest()
        dk = hashlib.pbkdf2_hmac("sha512", b"example-password", salt, 100000, 32)
        assert b64url_decode(uc2["hak"]) == hashlib.sha256(dk[16:]).digest()[:16]
        assert list(decrypt_key(b64_to_a32(uc2["k"]), bytes_to_a32(dk[:16]))) == bytes_to_a32(values[0])
    asyncio.run(flow())


def test_signup_then_verified_uses_once_and_never_persists_password():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        try:
            manager = Manager(bot)
            req, ctx = update(args=["NEW@EXAMPLE.invalid", "sample-password"])
            registered = AsyncMock()
            saved = SimpleNamespace(sid="new-session", master_key=[1, 2, 3, 4], user_handle="u")

            async def authenticate(tg_id, args, save):
                assert args == ["new@example.invalid", "sample-password"]
                await save(args[0], saved)
                return saved

            with patch("megabot.manager_service.begin_signup", new=registered), patch.object(bot, "authenticate", new=authenticate), \
                    patch.object(ms, "ensure_signup_keys", new=AsyncMock()):
                await manager.guard(manager.cmd_newaccount)(req, ctx)
                req.message.delete.assert_awaited_once()
                assert manager.pending_signup == ("new@example.invalid", "sample-password")
                assert await store.db.mega_accounts.count_documents({}) == 0
                verified, verify_ctx = update()
                await manager.guard(manager.cmd_verified)(verified, verify_ctx)
                account = await store.db.mega_accounts.find_one({"email": "new@example.invalid"})
                assert store.decode_session(account)["sid"] == "new-session"
                assert "sample-password" not in str(account)
                assert (await manager.get_state())["active_account_id"] == account["id"]
                assert manager.pending_signup is None
                assert manager.signup_timer is None
                registered.assert_awaited_once()
        finally:
            manager.clear_signup()
            await bot.http.aclose()
    run(check)


def test_signup_failure_has_cooldown_and_no_pending_credentials():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            req, ctx = update(args=["owner@example.invalid", "sample-password"])
            failed = AsyncMock(side_effect=MegaError(-4))
            with patch("megabot.manager_service.begin_signup", new=failed):
                await manager.guard(manager.cmd_newaccount)(req, ctx)
                assert manager.pending_signup is None and manager.signup_timer is None
                assert bot.fail_until["owner@example.invalid"] > 0
                assert await store.db.mega_accounts.count_documents({}) == 0
                await manager.guard(manager.cmd_newaccount)(req, ctx)
                failed.assert_awaited_once()
        finally:
            manager.clear_signup()
            await bot.http.aclose()
    run(check)


@pytest.mark.parametrize(
    ("scope", "renamed"),
    [("all", {"copy", "sub", "file"}), ("files", {"file"}), ("root", {"copy"})],
)
def test_new_folder_job_targets_only_created_account_and_imported_tree(scope, renamed):
    from megabot.client import Node, Tree

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await store.update_user(OWNER, prefix="Channel")
            # An unrelated account must never be selected by automatic switching.
            await store.db.mega_accounts.insert_one({"id": "old", "email": "old@example.invalid", "used": 0, "total": 1000})
            await manager.set_state(auto_switch=True)
            req, ctx = update(args=[scope])
            await manager.guard(manager.cmd_newjob)(req, ctx)
            link = "https://mega.nz/folder/ABCDEFGH#folderkey"
            req, ctx = update(message_text=link)
            await manager.guard(manager.on_text)(req, ctx)
            assert manager.folder_job["url"] == link

            req, ctx = update(args=["new@example.invalid", "password-for-test"])
            with patch("megabot.manager_service.begin_signup", new=AsyncMock()):
                await manager.guard(manager.cmd_newaccount)(req, ctx)
            assert manager.folder_job["email"] == "new@example.invalid"

            mock_client = SimpleNamespace(fetch_tree=AsyncMock(), rename_many=AsyncMock())
            tree = Tree(root="drive")
            tree.add(Node("copy", "drive", 1, "Movie", {"n": "Movie"}, [], []))
            tree.add(Node("sub", "copy", 1, "Season", {"n": "Season"}, [], []))
            tree.add(Node("file", "sub", 0, "episode.mkv", {"n": "episode.mkv"}, [], []))
            tree.add(Node("unrelated", "drive", 0, "keep.txt", {"n": "keep.txt"}, [], []))
            mock_client.fetch_tree.return_value = tree

            async def rename(items):
                assert {node.h for node, _ in items} == renamed
                assert all(name.startswith("Channel ") for _, name in items)
                return items, 0
            mock_client.rename_many.side_effect = rename

            async def authenticate(tg_id, args, save):
                await save(args[0], SimpleNamespace(sid="new", master_key=[1, 2, 3, 4], user_handle="u"))
                return mock_client

            async def operation(acc, fn, *args):
                assert acc["email"] == "new@example.invalid"
                if fn == ms.public_folder_nodes:
                    return [{"h": "copy", "t": 1}, {"h": "sub", "t": 1}, {"h": "file", "t": 0}]
                if fn == ms.import_folder_link:
                    return "copy"
                raise AssertionError(fn)

            async def share(acc, h, *, expected_count=None):
                assert expected_count == 3
                assert acc["email"] == "new@example.invalid" and h == "copy"
                return "https://mega.nz/folder/NEW#synthetic"

            req, ctx = update()
            with patch.object(bot, "authenticate", new=authenticate), patch.object(manager, "run", new=operation), \
                    patch.object(ms, "ensure_signup_keys", new=AsyncMock()), \
                    patch.object(manager, "account_client", new=AsyncMock(return_value=mock_client)), \
                    patch.object(manager, "refresh_storage", new=AsyncMock(return_value={"used": 0, "total": 1000})), \
                    patch.object(manager, "get_share_link", new=share), \
                    patch.object(ms, "folder_info", return_value={"name": "Movie", "size": 10, "files": 1, "folders": 2}):
                await manager.guard(manager.cmd_verified)(req, ctx)
            message = req.message.reply_text.return_value.edit_text.call_args.args[0]
            assert "https://mega.nz/folder/NEW#synthetic" in message
            assert manager.folder_job is None and manager.pending_signup is None
            assert mock_client.rename_many.await_count == 1
        finally:
            manager.clear_signup()
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


def test_folder_job_stops_before_share_on_partial_rename():
    from megabot.client import Node, Tree

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            tree = Tree(root="drive")
            tree.add(Node("copy", "drive", 1, "Movie", {"n": "Movie"}, [], []))
            client = SimpleNamespace(fetch_tree=AsyncMock(return_value=tree), rename_many=AsyncMock(return_value=([], 1)))
            acc = {"id": "new", "email": "new@example.invalid", "save_folder": None}
            async def operation(account, fn, *args):
                return [{"h": "copy", "t": 1}] if fn == ms.public_folder_nodes else "copy"

            req, ctx = update()
            with patch.object(manager, "run", new=operation), \
                    patch.object(manager, "account_client", new=AsyncMock(return_value=client)), \
                    patch.object(manager, "refresh_storage", new=AsyncMock(return_value={"used": 0, "total": 1000})), \
                    patch.object(manager, "get_share_link", new=AsyncMock()) as share, \
                    patch.object(ms, "folder_info", return_value={"name": "Movie", "size": 10, "files": 0, "folders": 1}):
                result = await manager.save_link(req, "https://mega.nz/folder/ABCDEFGH#key", account=acc, job_prefix="X", job_scope="all")
                assert result is False
                share.assert_not_awaited()
                assert "1 failed" in req.message.reply_text.return_value.edit_text.call_args.args[0]
        finally:
            await bot.http.aclose()
    run(check)


def test_signup_key_setup_uses_existing_keys_without_writing():
    async def flow():
        client = SimpleNamespace(request=AsyncMock(return_value=[{"pubk": "existing"}]))
        await ms.ensure_signup_keys(client)
        client.request.assert_awaited_once_with([{"a": "ug"}])
    asyncio.run(flow())


def test_signup_key_setup_prepares_missing_keys_without_relogin():
    async def flow():
        rsa = SimpleNamespace(p=3, q=5, d=7, u=2, n=15, e=3)
        client = SimpleNamespace(request=AsyncMock(side_effect=[[{}], [0]]), master_key=[1, 2, 3, 4])
        with patch("megabot.manager_service.RSA.generate", return_value=rsa):
            await ms.ensure_signup_keys(client)
        cmds = [call.args[0][0] for call in client.request.await_args_list]
        assert [cmd["a"] for cmd in cmds] == ["ug", "up"]
        assert "pubk" in cmds[-1] and "privk" in cmds[-1]
    asyncio.run(flow())


def test_folder_import_requires_unambiguous_copied_root():
    m = SimpleNamespace(
        master_key=[1, 2, 3, 4], request_id="id",
        _api_request=lambda cmd: {"f": [{"h": "child", "p": "other"}]}, get_files=lambda: {},
    )
    nodes = [{"h": "x", "p": "", "t": 1, "a": "attr", "_attrs": {"n": "Folder"}, "key": [5, 6, 7, 8]}]
    with pytest.raises(ValueError, match="exactly one"):
        ms.import_folder_link(m, "unused", "DEST", nodes, True)


def test_folder_share_is_created_with_account_session_and_returns_key():
    from megabot.crypto import b64url_decode

    async def flow():
        calls = []
        folder_key = [5, 6, 7, 8]
        node = {"h": "FOLDER01", "t": 1, "k": folder_key, "key": folder_key}

        def respond(req):
            assert req.url.params["sid"] == "saved"
            cmd, = json.loads(req.content)
            calls.append(cmd["a"])
            if cmd["a"] == "s2":
                assert cmd["n"] == "FOLDER01"
                assert cmd["s"] == [{"u": "EXP", "r": 0}]
                return httpx.Response(200, json=[{}])
            assert cmd["a"] == "l"
            return httpx.Response(200, json=["PUBLIC01"])

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = MegaClient(http, "saved", [1, 2, 3, 4], "owner")
            with patch.object(ms.SessionMega, "get_files", return_value={"FOLDER01": node}):
                link = await ms.run(client, ms.share_link, "FOLDER01")
        assert link.startswith("https://mega.nz/folder/PUBLIC01#")
        assert len(b64url_decode(link.split("#")[1])) == 16
        assert calls == ["s2", "l"]
    asyncio.run(flow())


def test_new_job_rejects_missing_prefix_and_never_requests_signup():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            req, ctx = update()
            with patch.object(ms, "begin_signup", new=AsyncMock()) as signup:
                await manager.guard(manager.cmd_newjob)(req, ctx)
                assert "prefix" in req.effective_chat.send_message.call_args.args[0]
                assert manager.folder_job is None
                signup.assert_not_awaited()
        finally:
            manager.clear_signup()
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


def test_signup_cooldown_and_manual_cancel():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            signup = AsyncMock()
            req, ctx = update(args=["new@example.invalid", "password-for-test"])
            with patch.object(ms, "begin_signup", new=signup):
                await manager.guard(manager.cmd_newaccount)(req, ctx)
                await manager.guard(manager.cmd_cancelnewaccount)(req, ctx)
                assert manager.pending_signup is None and manager.signup_timer is None
                req2, ctx2 = update(args=["second@example.invalid", "password-for-test"])
                await manager.guard(manager.cmd_newaccount)(req2, ctx2)
                signup.assert_awaited_once()
                assert "Wait two minutes" in req2.effective_chat.send_message.call_args.args[0]
        finally:
            manager.clear_signup()
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


def test_job_settings_are_owner_only_persistent_and_snapshotted():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await store.update_user(OWNER, prefix="Channel")
            req, ctx = update()
            await manager.guard(manager.cmd_jobsettings)(req, ctx)
            keyboard = req.effective_chat.send_message.call_args.kwargs["reply_markup"]
            assert len(keyboard.inline_keyboard) == 3
            assert all("ON" in row[0].text for row in keyboard.inline_keyboard)

            denied, ctx = update(owner=OWNER + 1)
            denied.callback_query = SimpleNamespace(
                data="jobtoggle:files", answer=AsyncMock(), edit_message_text=AsyncMock()
            )
            await manager.guard(manager.on_job_settings)(denied, ctx)
            assert (await manager.job_settings())["files"]
            denied.callback_query.answer.assert_awaited_once()

            req.callback_query = SimpleNamespace(
                data="jobtoggle:files", answer=AsyncMock(), edit_message_text=AsyncMock()
            )
            await manager.guard(manager.on_job_settings)(req, ctx)
            assert await manager.job_settings() == {"root": True, "folders": True, "files": False}
            assert await Manager(bot).job_settings() == {"root": True, "folders": True, "files": False}

            job_update, ctx = update()
            await manager.guard(manager.cmd_newjob)(job_update, ctx)
            assert manager.folder_job["scope"] == {"root": True, "folders": True, "files": False}
            # Changes after the job starts apply to the following job.
            await manager.guard(manager.on_job_settings)(req, ctx)
            assert (await manager.job_settings())["files"] is True
            assert manager.folder_job["scope"]["files"] is False
        finally:
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


@pytest.mark.parametrize("root", [False, True])
@pytest.mark.parametrize("folders", [False, True])
@pytest.mark.parametrize("files", [False, True])
def test_new_job_rename_switch_combinations(root, folders, files):
    from megabot.client import Node, Tree

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            tree = Tree(root="drive")
            tree.add(Node("copy", "drive", 1, "Movie", {"n": "Movie"}, [], []))
            tree.add(Node("sub", "copy", 1, "Season", {"n": "Season"}, [], []))
            tree.add(Node("file", "sub", 0, "episode.mkv", {"n": "episode.mkv"}, [], []))
            tree.add(Node("other", "drive", 0, "untouched.mkv", {"n": "untouched.mkv"}, [], []))
            client = SimpleNamespace(fetch_tree=AsyncMock(return_value=tree), rename_many=AsyncMock())
            expected = {name for name, selected in (("copy", root), ("sub", folders), ("file", files)) if selected}

            async def rename(items):
                assert {node.h for node, _ in items} == expected
                assert all(new.startswith("Channel ") for _, new in items)
                return items, 0
            client.rename_many.side_effect = rename
            acc = {"id": "new", "email": "new@example.invalid", "label": "New", "save_folder": None}

            async def operation(account, fn, *args):
                assert account["id"] == "new"
                if fn == ms.public_folder_nodes:
                    return [{"h": "copy", "t": 1}, {"h": "sub", "t": 1}, {"h": "file", "t": 0}]
                if fn == ms.import_folder_link:
                    assert args[-1] is True
                    return "copy"
                raise AssertionError(f"Unexpected operation: {fn}")

            req, ctx = update()
            flags = {"root": root, "folders": folders, "files": files}
            # Legacy saveprefix must not run when every job option is off.
            await manager.set_state(prefix="legacy")
            with patch.object(manager, "run", new=operation), \
                    patch.object(manager, "account_client", new=AsyncMock(return_value=client)), \
                    patch.object(manager, "refresh_storage", new=AsyncMock(return_value={"used": 0, "total": 1000})), \
                    patch.object(manager, "get_share_link", new=AsyncMock(return_value="https://mega.nz/folder/NEW#key")) as share, \
                    patch.object(ms, "folder_info", return_value={"name": "Movie", "size": 10, "files": 1, "folders": 2}):
                result = await manager.save_link(
                    req, "https://mega.nz/folder/ABCDEFGH#key", account=acc,
                    job_prefix="Channel" if expected else None, job_scope=flags,
                )
            assert result is True
            share.assert_awaited_once_with(acc, "copy", expected_count=3)
            assert client.rename_many.await_count == (1 if expected else 0)
            assert client.fetch_tree.await_count == (1 if expected else 0)
        finally:
            await bot.http.aclose()
    run(check)


def test_new_job_all_switches_off_allows_no_prefix():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await manager.set_state(job_rename={"root": False, "folders": False, "files": False})
            req, ctx = update()
            await manager.guard(manager.cmd_newjob)(req, ctx)
            assert manager.folder_job == {
                "prefix": None, "scope": {"root": False, "folders": False, "files": False},
            }
        finally:
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


def test_job_settings_callback_routes_do_not_conflict_with_existing_buttons():
    from telegram import Update
    from telegram.ext import CallbackQueryHandler

    async def check(store):
        app = build_application("1234:synthetic", store, OWNER)
        try:
            for data in ("jobsettings", "autocreatetoggle", "jobtoggle:root", "jobtoggle:folders", "jobtoggle:files",
                         "toggle:folders", "auth:12345", "o:one:folder"):
                event = Update.de_json({
                    "update_id": 1,
                    "callback_query": {
                        "id": "test", "chat_instance": "private", "data": data,
                        "from": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                        "message": {"message_id": 4, "date": 1, "chat": {"id": OWNER, "type": "private"}},
                    },
                }, app.bot)
                matching = [h for h in app.handlers[0] if isinstance(h, CallbackQueryHandler) and h.check_update(event)]
                assert len(matching) == 1, data
            event = Update.de_json({
                "update_id": 2,
                "callback_query": {
                    "id": "test", "chat_instance": "private", "data": "jobtoggle:other",
                    "from": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                    "message": {"message_id": 4, "date": 1, "chat": {"id": OWNER, "type": "private"}},
                },
            }, app.bot)
            assert not any(isinstance(h, CallbackQueryHandler) and h.check_update(event) for h in app.handlers[0])
        finally:
            await app.post_shutdown(app)
    run(check)


def test_explicit_scope_is_a_one_job_override():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await manager.set_state(job_rename={"root": False, "folders": True, "files": False})
            await store.update_user(OWNER, prefix="X")
            req, ctx = update(args=["files"])
            await manager.guard(manager.cmd_newjob)(req, ctx)
            assert manager.folder_job["scope"] == {"root": False, "folders": False, "files": True}
            assert await manager.job_settings() == {"root": False, "folders": True, "files": False}
        finally:
            manager.clear_folder_job()
            await bot.http.aclose()
    run(check)


def test_mail_tm_inbox_creation_and_polling_without_network_retries():
    from megabot import temporary_mail
    from megabot.crypto import b64url_encode

    async def flow():
        code = b64url_encode(b"ConfirmCodeV2" + b"x" * 24)
        msg_id = "a" * 24
        calls = []
        def respond(request):
            calls.append(request)
            assert request.url.host == "api.mail.tm"
            if request.url.path == "/domains":
                assert "authorization" not in request.headers
                return httpx.Response(200, json={"hydra:member": [
                    {"domain": "example.invalid", "isActive": True, "isPrivate": False}]})
            if request.url.path == "/accounts":
                assert "authorization" not in request.headers
                assert json.loads(request.content)["address"].endswith("@example.invalid")
                return httpx.Response(201, json={"id": "b" * 24})
            if request.url.path == "/token":
                assert "authorization" not in request.headers
                return httpx.Response(200, json={"token": "SYNTHETIC.TOKEN"})
            assert request.headers["authorization"] == "Bearer SYNTHETIC.TOKEN"
            if request.url.path == "/messages":
                if sum(r.url.path == "/messages" for r in calls) == 1:
                    return httpx.Response(200, json={"hydra:member": []})
                return httpx.Response(200, json={"hydra:member": [{"id": msg_id}]})
            assert request.url.path == f"/messages/{msg_id}"
            return httpx.Response(200, json={"html": [f'<a href="https://mega.nz/#confirm{code}">Verify</a>']})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            inbox = await temporary_mail.create_inbox(http)
            result = await temporary_mail.wait_for_confirmation(http, inbox, attempts=3, interval=0)
        assert inbox.email.endswith("@example.invalid") and result == code
        assert [r.url.path for r in calls] == ["/domains", "/accounts", "/token", "/messages", "/messages", f"/messages/{msg_id}"]
        assert "SYNTHETIC.TOKEN" not in repr(inbox)
    asyncio.run(flow())


def test_mail_tm_rejects_invalid_urls_and_stops_on_rate_limit():
    from megabot import temporary_mail
    from megabot.crypto import b64url_encode

    code = b64url_encode(b"ConfirmCodeV2" + b"x" * 24)
    message = {"html": [f'<a href="https://mega.nz.attacker.invalid/#confirm{code}">fake</a>',
                        f'<a href="http://mega.nz/#confirm{code}">insecure</a>']}
    assert temporary_mail.find_confirmation(message) is None

    async def flow():
        requests = []
        def rate_limited(req):
            requests.append(req)
            return httpx.Response(429)
        async with httpx.AsyncClient(transport=httpx.MockTransport(rate_limited)) as http:
            inbox = temporary_mail.Inbox("sample@example.invalid", "token", "a" * 24)
            with pytest.raises(temporary_mail.TemporaryMailError):
                await temporary_mail.wait_for_confirmation(http, inbox, attempts=5, interval=0)
        assert len(requests) == 1
    asyncio.run(flow())


def test_signup_confirmation_uses_one_request_and_requires_expected_email():
    from megabot.crypto import b64url_encode

    async def flow():
        client = SimpleNamespace(request=AsyncMock(return_value=[[b64url_encode(b"other@example.invalid"), "name", "USER", 2]]))
        with pytest.raises(ValueError, match="did not match"):
            await ms.confirm_signup(client, "SYNTHETIC", "owner@example.invalid")
        client.request.assert_awaited_once_with([{"a": "ud2", "c": "SYNTHETIC"}])

        client.request.reset_mock()
        client.request.return_value = [[[b64url_encode(b"owner@example.invalid"), "name", "USER", 2]]]
        await ms.confirm_signup(client, "SYNTHETIC", "owner@example.invalid")
        client.request.assert_awaited_once()
    asyncio.run(flow())


def test_autocreate_owner_only_and_settings_persist():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            req, ctx = update(owner=OWNER + 1, args=["on"])
            await manager.guard(manager.cmd_autocreate)(req, ctx)
            assert not (await manager.get_state()).get("auto_create", False)
            req.message.reply_text.assert_awaited_once()

            req, ctx = update(args=["on"])
            await manager.guard(manager.cmd_autocreate)(req, ctx)
            assert (await Manager(bot).get_state())["auto_create"] is True
            assert "Passwords are not saved" in req.effective_chat.send_message.call_args.args[0]
            req, ctx = update(args=["off"])
            await manager.guard(manager.cmd_autocreate)(req, ctx)
            assert (await manager.get_state())["auto_create"] is False
        finally:
            await bot.http.aclose()
    run(check)


def test_automatic_folder_creates_one_account_then_imports_and_shares():
    from megabot import temporary_mail

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await manager.set_state(auto_create=True, job_rename={"root": False, "folders": True, "files": True})
            await store.update_user(OWNER, prefix="Channel")
            saved = SimpleNamespace(sid="new-session", master_key=[1, 2, 3, 4], user_handle="u")
            events, generated_passwords = [], []
            async def signup(client, email, password, name):
                events.append("signup")
                generated_passwords.append(password)
                assert email == "synthetic@example.invalid" and name == "synthetic"
            async def confirm(client, code, email):
                assert code == "code" and email == "synthetic@example.invalid"
                events.append("confirm")
            async def authenticate(uid, args, save):
                events.append("login")
                assert args[1] == generated_passwords[0]
                await save(args[0], saved)
                return saved
            async def finish(req, url, *, account, job_prefix, job_scope, cancelled):
                events.append("copy-rename-share")
                assert account["email"] == "synthetic@example.invalid"
                assert url.endswith("#key") and job_prefix == "Channel"
                assert job_scope == {"root": False, "folders": True, "files": True}
                assert not cancelled.is_set()
                return True
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#key")
            with patch.object(temporary_mail, "create_inbox", new=AsyncMock(return_value=temporary_mail.Inbox("synthetic@example.invalid", "token", "a" * 24))) as inbox, \
                    patch.object(temporary_mail, "wait_for_confirmation", new=AsyncMock(return_value="code")), \
                    patch.object(ms, "begin_signup", new=signup), patch.object(ms, "confirm_signup", new=confirm), \
                    patch.object(ms, "ensure_signup_keys", new=AsyncMock()), patch.object(bot, "authenticate", new=authenticate), \
                    patch.object(manager, "save_link", new=finish):
                await manager.guard(manager.on_text)(req, ctx)
                inbox.assert_awaited_once()
            assert events == ["signup", "confirm", "login", "copy-rename-share"]
            account = await store.db.mega_accounts.find_one({"email": "synthetic@example.invalid"})
            assert store.decode_session(account)["sid"] == "new-session"
            assert generated_passwords[0] not in str(account)
            assert manager.auto_cancel is None and not bot.busy_accounts
        finally:
            await bot.http.aclose()
    run(check)


def test_auto_cancellation_interrupts_wait_and_does_not_login():
    from megabot import temporary_mail

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        waiting = asyncio.Event()
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)
            async def wait_for_mail(http, email, *, cancelled):
                waiting.set()
                await cancelled.wait()
                raise asyncio.CancelledError
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#key")
            with patch.object(temporary_mail, "create_inbox", new=AsyncMock(return_value=temporary_mail.Inbox("synthetic@example.invalid", "token", "a" * 24))), \
                    patch.object(temporary_mail, "wait_for_confirmation", new=wait_for_mail), \
                    patch.object(ms, "begin_signup", new=AsyncMock()), \
                    patch.object(bot, "authenticate", new=AsyncMock()) as login:
                task = asyncio.create_task(manager.guard(manager.on_text)(req, ctx))
                await asyncio.wait_for(waiting.wait(), timeout=2)
                cancel_req, cancel_ctx = update()
                await manager.guard(manager.cmd_cancelauto)(cancel_req, cancel_ctx)
                await asyncio.wait_for(task, timeout=2)
                login.assert_not_awaited()
                assert "stopped" in req.message.reply_text.return_value.edit_text.call_args.args[0]
            assert not bot.busy_accounts and manager.auto_cancel is None
        finally:
            await bot.http.aclose()
    run(check)


def test_auto_stops_after_mail_service_failure_without_creating_an_account():
    from megabot import temporary_mail

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#one https://mega.nz/folder/IJKLMNOP#two")
            with patch.object(temporary_mail, "create_inbox", new=AsyncMock(side_effect=temporary_mail.TemporaryMailError("down"))) as inbox, \
                    patch.object(ms, "begin_signup", new=AsyncMock()) as signup:
                await manager.guard(manager.on_text)(req, ctx)
                inbox.assert_awaited_once()
                signup.assert_not_awaited()
                assert await store.db.mega_accounts.count_documents({}) == 0
                assert "stopped" in req.message.reply_text.return_value.edit_text.call_args.args[0]
        finally:
            await bot.http.aclose()
    run(check)


def test_cancellation_stops_between_rename_batches_without_replay():
    from megabot.client import Node

    async def flow():
        event = asyncio.Event()
        client = MegaClient(None, master_key=[1, 2, 3, 4])
        nodes = [(Node(f"file{i}", "parent", 0, f"{i}.txt", {"n": f"{i}.txt"},
                       [1] * 8, [1] * 4), f"new{i}.txt") for i in range(3)]

        async def first_request(commands):
            event.set()
            return [0]

        client.request = AsyncMock(side_effect=first_request)
        with pytest.raises(asyncio.CancelledError):
            await client.rename_many(nodes, batch=1, cancel_event=event)
        assert client.request.await_count == 1
    asyncio.run(flow())


def test_autocreate_cooldown_wait_is_cancellable():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)
            manager.signup_after = __import__("time").time() + 120
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#key")
            with patch("megabot.temporary_mail.create_inbox", new=AsyncMock()) as inbox:
                task = asyncio.create_task(manager.guard(manager.on_text)(req, ctx))
                while manager.auto_cancel is None:
                    await asyncio.sleep(0)
                cancel_req, cancel_ctx = update()
                await manager.guard(manager.cmd_cancelauto)(cancel_req, cancel_ctx)
                await asyncio.wait_for(task, timeout=2)
                inbox.assert_not_awaited()
                assert "stopped" in req.message.reply_text.return_value.edit_text.call_args.args[0]
        finally:
            await bot.http.aclose()
    run(check)


def test_folder_export_includes_keys_for_all_descendants():
    from Crypto.Cipher import AES
    from mega.crypto import a32_to_str, base64_url_decode

    share_key = b"S" * 16
    nodes = {
        "ROOTNODE": {"h": "ROOTNODE", "t": 1, "p": "DRIVEROOT", "key": [1, 2, 3, 4]},
        "CHILDDIR": {"h": "CHILDDIR", "t": 1, "p": "ROOTNODE", "key": [5, 6, 7, 8]},
        "FILE0001": {"h": "FILE0001", "t": 0, "p": "CHILDDIR", "key": [1, 2, 3, 4, 5, 6, 7, 8]},
        "OUTSIDE1": {"h": "OUTSIDE1", "t": 0, "p": "DRIVEROOT", "key": [1] * 8},
    }
    requests = []
    def request(cmd):
        requests.append(cmd)
        return "PUBLIC" if isinstance(cmd, dict) else {}
    m = SimpleNamespace(get_files=lambda: nodes, master_key=[9, 8, 7, 6], request_id="test", _api_request=request)
    ms.share_link(m, "ROOTNODE", b64url_encode(share_key), 3)
    payload = requests[0][0]["cr"]
    assert payload[0] == ["ROOTNODE"]
    assert set(payload[1]) == {"ROOTNODE", "CHILDDIR", "FILE0001"}
    triples = payload[2]
    assert len(triples) == 9
    cipher = AES.new(share_key, AES.MODE_ECB)
    for i in range(0, len(triples), 3):
        share_idx, node_idx, encrypted = triples[i:i + 3]
        assert share_idx == 0
        assert cipher.decrypt(base64_url_decode(encrypted)) == a32_to_str(nodes[payload[1][node_idx]]["key"])


def test_folder_export_refuses_incomplete_tree_before_writing():
    root = {"h": "ROOTNODE", "t": 1, "p": "DRIVEROOT", "key": [1, 2, 3, 4]}
    m = SimpleNamespace(get_files=lambda: {"ROOTNODE": root}, master_key=[9, 8, 7, 6],
                        request_id="test", _api_request=AsyncMock())
    with pytest.raises(ValueError, match="incomplete"):
        ms.share_link(m, "ROOTNODE", b64url_encode(b"S" * 16), 2)
    m._api_request.assert_not_called()


def test_public_folder_with_missing_key_stops_safely():
    m = SimpleNamespace(api=lambda *args, **kwargs: {"f": [{"t": 1, "h": "MISSING", "p": "", "k": "", "a": "unused"}]})
    with pytest.raises(ValueError, match="key is unavailable"):
        ms.public_folder_nodes(m, "https://mega.nz/folder/PUBLIC01#" + a32_to_b64([1, 2, 3, 4]))


def test_empty_copy_response_resolves_only_matching_complete_tree():
    attrs_root = {"n": "Folder"}
    attrs_child = {"n": "movie.mkv"}
    nodes = [
        {"h": "OLDROOT1", "p": "", "t": 1, "a": "root-attr", "_attrs": attrs_root, "key": [1, 2, 3, 4]},
        {"h": "OLDFILE1", "p": "OLDROOT1", "t": 0, "a": "file-attr", "_attrs": attrs_child, "key": [1, 2, 3, 4, 5, 6, 7, 8]},
    ]
    before = {"DESTROOT": {"t": 2}}
    after = {
        **before,
        "NEWROOT1": {"p": "DESTROOT", "t": 1, "a": attrs_root, "key": [1, 2, 3, 4]},
        "NEWFILE1": {"p": "NEWROOT1", "t": 0, "a": attrs_child, "key": [1, 2, 3, 4, 5, 6, 7, 8]},
    }
    calls = []
    def get_files():
        calls.append("read")
        return before if len(calls) == 1 else after
    def request(cmd):
        calls.append("write")
        return []
    m = SimpleNamespace(get_files=get_files, master_key=[9, 8, 7, 6], request_id="test", _api_request=request)
    assert ms.import_folder_link(m, "unused", "DESTROOT", nodes, True) == "NEWROOT1"
    assert calls == ["read", "write", "read"]


def test_empty_copy_response_refuses_ambiguous_or_incomplete_result():
    nodes = [{"h": "OLDROOT1", "p": "", "t": 1, "a": "attr", "_attrs": {"n": "Folder"}, "key": [1, 2, 3, 4]}]
    root = {"p": "DESTROOT", "t": 1, "a": {"n": "Folder"}, "key": [1, 2, 3, 4]}
    for after in ({"DESTROOT": {"t": 2}},
                  {"DESTROOT": {"t": 2}, "NEWROOT1": root, "NEWROOT2": root}):
        reads = iter([{"DESTROOT": {"t": 2}}, after])
        calls = []
        m = SimpleNamespace(get_files=lambda: next(reads), master_key=[9, 8, 7, 6], request_id="test",
                            _api_request=lambda cmd: calls.append(cmd) or [])
        with pytest.raises(ValueError, match="outcome is uncertain"):
            ms.import_folder_link(m, "unused", "DESTROOT", nodes, True)
        assert len(calls) == 1


def test_auto_signup_stops_and_reports_mega_rate_limit():
    from megabot import temporary_mail

    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#key")
            inbox = temporary_mail.Inbox("synthetic@example.invalid", "token", "a" * 24)
            with patch.object(temporary_mail, "create_inbox", new=AsyncMock(return_value=inbox)), \
                    patch.object(ms, "begin_signup", new=AsyncMock(side_effect=MegaError(-4))) as signup, \
                    patch.object(bot, "authenticate", new=AsyncMock()) as login:
                await manager.guard(manager.on_text)(req, ctx)
                assert "MEGA error -4" in req.message.reply_text.return_value.edit_text.call_args.args[0]
                signup.assert_awaited_once()
                login.assert_not_awaited()
                assert not bot.busy_accounts
        finally:
            await bot.http.aclose()
    run(check)


def test_invalid_source_tree_does_not_issue_copy_request():
    nodes = [
        {"h": "ROOTONE1", "p": "", "t": 1, "a": "attr", "_attrs": {"n": "A"}, "key": [1, 2, 3, 4]},
        {"h": "ROOTTWO2", "p": "", "t": 1, "a": "attr", "_attrs": {"n": "B"}, "key": [5, 6, 7, 8]},
    ]
    request = AsyncMock()
    m = SimpleNamespace(master_key=[9, 8, 7, 6], request_id="test", _api_request=request)
    with pytest.raises(ValueError, match="ambiguous"):
        ms.import_folder_link(m, "unused", "DESTROOT", nodes, True)
    request.assert_not_called()


def test_automatic_folder_messages_are_queued_and_serialized():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)

            async def process(req, url, prefix, scope):
                calls.append(url)
                if len(calls) == 1:
                    entered.set()
                    await release.wait()
                return True

            first, ctx1 = update(message_text="https://mega.nz/folder/ABCDEFGH#one")
            second, ctx2 = update(message_text="https://mega.nz/folder/IJKLMNOP#two")
            with patch.object(manager, "auto_folder", new=process):
                one = asyncio.create_task(manager.guard(manager.on_text)(first, ctx1))
                await asyncio.wait_for(entered.wait(), 2)
                two = asyncio.create_task(manager.guard(manager.on_text)(second, ctx2))
                for _ in range(1000):
                    if second.effective_chat.send_message.await_count:
                        break
                    await asyncio.sleep(0.001)
                assert "queued" in second.effective_chat.send_message.call_args.args[0]
                assert len(calls) == 1 and manager.auto_waiting == 1
                release.set()
                await asyncio.wait_for(asyncio.gather(one, two), 2)
            assert calls == ["https://mega.nz/folder/ABCDEFGH#one", "https://mega.nz/folder/IJKLMNOP#two"]
            assert manager.auto_waiting == 0
        finally:
            release.set()
            await bot.http.aclose()
    run(check)


def test_queued_auto_link_is_not_processed_after_mode_stops():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        try:
            await store.update_user(OWNER, prefix="Channel")
            await manager.set_state(auto_create=True)
            async def process(req, url, prefix, scope):
                calls.append(url)
                entered.set()
                await release.wait()
                await manager.set_state(auto_create=False)
                return False

            first, ctx1 = update(message_text="https://mega.nz/folder/ABCDEFGH#one")
            second, ctx2 = update(message_text="https://mega.nz/folder/IJKLMNOP#two")
            with patch.object(manager, "auto_folder", new=process), \
                    patch.object(manager, "save_link", new=AsyncMock()) as legacy:
                one = asyncio.create_task(manager.guard(manager.on_text)(first, ctx1))
                await asyncio.wait_for(entered.wait(), 2)
                two = asyncio.create_task(manager.guard(manager.on_text)(second, ctx2))
                for _ in range(1000):
                    if second.effective_chat.send_message.await_count:
                        break
                    await asyncio.sleep(0.001)
                release.set()
                await asyncio.wait_for(asyncio.gather(one, two), 2)
                legacy.assert_not_awaited()
            assert len(calls) == 1
            assert "not processed" in second.effective_chat.send_message.call_args.args[0]
            assert manager.auto_waiting == 0
        finally:
            release.set()
            await bot.http.aclose()
    run(check)


def test_automatic_queue_limit_rejects_extra_link_without_starting_job():
    async def check(store):
        bot = MegaRenamerBot(store, OWNER)
        manager = Manager(bot)
        try:
            await manager.set_state(auto_create=True)
            await manager.lock.acquire()
            manager.auto_waiting = 10
            req, ctx = update(message_text="https://mega.nz/folder/ABCDEFGH#key")
            with patch.object(manager, "auto_folder", new=AsyncMock()) as run_auto:
                await manager.guard(manager.on_text)(req, ctx)
                run_auto.assert_not_awaited()
                assert "queue is full" in req.effective_chat.send_message.call_args.args[0]
                assert manager.auto_waiting == 10
        finally:
            if manager.lock.locked():
                manager.lock.release()
            await bot.http.aclose()
    run(check)
