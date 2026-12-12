#!/usr/bin/env python3
"""Test local de T15-T17 de ws-validate.py contre un FAUX démon WebSocket.

Il ne prouve PAS que le vrai CLI SimpleX accepte ces commandes (c'est le rôle
du run ws-validate sur un vrai démon) : il prouve que la logique de test
elle-même est correcte — PASS sur une conversation conforme à la doc officielle,
FAIL quand le démon rejette une réaction, WARN quand les étapes humaines
ne sont pas jouées. Les trames du faux démon suivent la forme documentée
(bots/api/EVENTS.md) ; ce sont des fixtures synthétiques, pas des captures.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile

import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
VALIDATE = os.path.join(HERE, "ws-validate.py")
CID, ITEM, GID = 7, 42, 5
PHONE = {"contactId": CID, "localDisplayName": "phone"}
GROUP_INFO = {"groupId": GID, "localDisplayName": "maison"}
MEMBER = {"localDisplayName": "alice", "memberRole": "member"}


def msg_item(item_id, direction, content, chat_info, file=None, extra_dir=None):
    chat_dir = {"type": direction}
    if extra_dir:
        chat_dir.update(extra_dir)
    ci = {"itemId": item_id, "meta": {"itemId": item_id, "chatDir": chat_dir},
          "content": {"type": "rcvMsgContent" if direction.endswith("Rcv") else "sndMsgContent",
                      "msgContent": content}}
    if file:
        ci["file"] = file
    return {"chatInfo": chat_info, "chatItem": ci}


DIRECT = {"type": "direct", "contact": PHONE}
GROUP = {"type": "group", "groupInfo": GROUP_INFO}


def reaction_frame(added):
    return {"type": "chatItemReaction", "added": added, "reaction": {
        "chatInfo": DIRECT,
        "chatReaction": {"chatDir": {"type": "directRcv"}, "sentAt": "2026-01-01T00:00:00Z",
                         "chatItem": {"itemId": ITEM}, "reaction": {"type": "emoji", "emoji": "👍"}}}}


def timeline(inbox_file):
    voice = {"type": "voice", "text": "", "duration": 3}
    f = {"fileId": 9, "fileName": "v.m4a"}
    return [
        reaction_frame(True), reaction_frame(False),
        {"type": "newChatItems", "chatItems": [msg_item(50, "directRcv", voice, DIRECT, f)]},
        {"type": "rcvFileComplete", "chatItem": {"file": {"filePath": inbox_file}}},
        {"type": "receivedGroupInvitation", "groupInfo": GROUP_INFO},
        {"type": "newChatItems", "chatItems": [msg_item(
            60, "groupRcv", {"type": "text", "text": "salut"}, GROUP,
            extra_dir={"groupMember": MEMBER})]},
        {"type": "memberRole", "groupInfo": GROUP_INFO, "byMember": MEMBER, "member": MEMBER,
         "fromRole": "member", "toRole": "admin"},
        {"type": "joinedGroupMember", "groupInfo": GROUP_INFO, "member": MEMBER},
        {"type": "leftMember", "groupInfo": GROUP_INFO, "member": MEMBER},
        {"type": "deletedMember", "groupInfo": GROUP_INFO, "byMember": MEMBER, "deletedMember": MEMBER,
         "withMessages": False},
        {"type": "groupUpdated", "fromGroup": GROUP_INFO, "toGroup": dict(GROUP_INFO, localDisplayName="x")},
    ]


def mention_item(text, mentions, user_mention):
    """Item de groupe avec mentions, au format observé sur le CLI 7.1.5."""
    return {"chatInfo": {"type": "group", "groupInfo": {"groupId": 81}}, "chatItem": {
        "chatDir": {"type": "groupRcv" if user_mention else "groupSnd"},
        "meta": {"itemId": 90, "itemText": text, "userMention": user_mention},
        "content": {"type": "rcvMsgContent" if user_mention else "sndMsgContent",
                    "msgContent": {"type": "text", "text": text}},
        "mentions": {n: {"memberRef": {"groupMemberId": i, "displayName": n}} for n, i in mentions.items()},
        "formattedText": [{"format": {"type": "mention", "memberName": n}, "text": "@" + n} for n in mentions]}}


class Mock:
    def __init__(self, inbox_file, reject_reaction=False):
        self.clients = set()
        self.inbox_file = inbox_file
        self.reject_reaction = reject_reaction
        self.seen = []

    async def reply(self, ws, cid, resp):
        await ws.send(json.dumps({"corrId": cid, "resp": resp}))

    async def broadcast_later(self):
        await asyncio.sleep(0.3)
        for resp in timeline(self.inbox_file):
            for c in list(self.clients):
                await c.send(json.dumps({"corrId": None, "resp": resp}))

    async def handler(self, ws):
        self.clients.add(ws)
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                cid, cmd = msg.get("corrId"), msg.get("cmd")
                if not isinstance(cmd, str):
                    continue
                self.seen.append(cmd)
                await self.on_cmd(ws, cid, cmd)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)

    async def on_cmd(self, ws, cid, cmd):
        if cmd in ("/version", "/help"):
            await self.reply(ws, cid, {"type": "versionInfo"})
        elif cmd == "/contacts":
            await self.reply(ws, cid, {"type": "contactsList", "contacts": [PHONE]})
        elif cmd.startswith("@phone "):
            await self.reply(ws, cid, {"type": "newChatItems", "chatItems": [
                msg_item(ITEM, "directSnd", {"type": "text", "text": "ping"}, DIRECT)]})
            asyncio.create_task(self.broadcast_later())
            if getattr(self, "peer", None) is not None:
                asyncio.create_task(self.peer.emit_ping())
        elif cmd.startswith("/_reaction "):
            m = re.match(rf"/_reaction @{CID} {ITEM} (on|off) (\{{.*\}})$", cmd)
            if self.reject_reaction or not m:
                await self.reply(ws, cid, {"type": "chatCmdError", "chatError": {"type": "error"}})
            else:
                json.loads(m.group(2))
                await self.reply(ws, cid, reaction_frame(m.group(1) == "on") | {})
        elif cmd.startswith(f"/_send @{CID} json "):
            composed = json.loads(cmd.split(" json ", 1)[1])
            mc = composed[0]["msgContent"]
            assert mc["type"] == "voice" and isinstance(mc["duration"], int), mc
            f = {"fileId": 10, "fileName": os.path.basename(composed[0]["fileSource"]["filePath"])}
            await self.reply(ws, cid, {"type": "newChatItems", "chatItems": [
                msg_item(51, "directSnd", mc, DIRECT, f)]})
            for c in list(self.clients):
                await c.send(json.dumps({"corrId": None, "resp": {"type": "sndFileCompleteXFTP"}}))
        elif cmd.startswith("/group t19groupe"):
            await self.reply(ws, cid, {"type": "groupCreated", "groupInfo": {
                "groupId": 81, "localDisplayName": "t19groupe"}})
        elif cmd.startswith("/_add #81 "):
            if getattr(self, "peer", None) is not None:
                asyncio.create_task(self.peer.emit({"type": "receivedGroupInvitation",
                                                    "groupInfo": {"groupId": 71}}))
            await self.reply(ws, cid, {"type": "sentGroupInvitation"})
        elif cmd == "/_members #81":
            await self.reply(ws, cid, {"type": "groupMembers", "group": {"members": [
                {"groupMemberId": 4, "memberContactId": CID, "localDisplayName": "phone",
                 "memberRole": "member", "memberStatus": "connected"}]}})
        elif cmd.startswith("/_leave #81"):
            await self.reply(ws, cid, {"type": "leftGroup"})
        elif cmd.startswith("/_send #81 json "):
            composed = json.loads(cmd.split(" json ", 1)[1])[0]
            ments = composed["mentions"]
            txt = composed["msgContent"]["text"]
            if any(i != 4 for i in ments.values()):
                await self.reply(ws, cid, {"type": "chatCmdError", "chatError": {
                    "type": "errorStore", "storeError": {"type": "groupMemberNotFound", "groupMemberId": 99999}}})
            elif "@" in txt and any(f"@{k}" not in txt and f"@'{k}'" not in txt for k in ments):
                await self.reply(ws, cid, {"type": "chatCmdError", "chatError": {
                    "type": "errorStore", "storeError": {"type": "invalidMention"}}})
            else:
                item = mention_item(composed["msgContent"]["text"], ments, False)
                await self.reply(ws, cid, {"type": "newChatItems", "chatItems": [item]})
                if getattr(self, "peer", None) is not None and ments:
                    asyncio.create_task(self.peer.emit({"type": "newChatItems", "chatItems": [
                        mention_item(composed["msgContent"]["text"], ments, True)]}))
        elif cmd.startswith("/group "):
            await self.reply(ws, cid, {"type": "groupCreated", "groupInfo": {
                "groupId": 80, "localDisplayName": cmd.split()[1]}})
        elif cmd.startswith("/_add #80 "):
            if getattr(self, "peer", None) is not None:
                asyncio.create_task(self.peer.emit({"type": "receivedGroupInvitation",
                                                    "groupInfo": {"groupId": 70}}))
            await self.reply(ws, cid, {"type": "sentGroupInvitation"})
        elif cmd == "/_members #80":
            await self.reply(ws, cid, {"type": "groupMembers", "group": {"groupInfo": {"groupId": 80}, "members": [
                {"groupMemberId": 4, "memberContactId": CID, "localDisplayName": "phone",
                 "memberRole": getattr(self, "t18_role", "member"), "memberStatus": "connected"}]}})
        elif cmd.startswith("/_member role #80 4 "):
            self.t18_role = cmd.split()[-1]
            if getattr(self, "peer", None) is not None:
                asyncio.create_task(self.peer.emit({"type": "memberRole", "toRole": self.t18_role,
                                                    "fromRole": "member", "groupInfo": {"groupId": 70}}))
            await self.reply(ws, cid, {"type": "membersRoleUser", "toRole": self.t18_role})
        elif cmd.startswith("/gp t18groupe t18groupe2"):
            await self.reply(ws, cid, {"type": "groupUpdated"})
        elif cmd == "/_remove #80 4":
            if getattr(self, "peer", None) is not None:
                asyncio.create_task(self.peer.emit({"type": "deletedMemberUser", "groupInfo": {"groupId": 70}}))
            await self.reply(ws, cid, {"type": "userDeletedMember"})
        elif cmd == "/_leave #80":
            await self.reply(ws, cid, {"type": "leftGroup"})
        elif cmd.startswith(f"/_join #{GID}"):
            await self.reply(ws, cid, {"type": "userAcceptedGroupSent"})
        elif cmd.startswith(f"/_send #{GID} json "):
            await self.reply(ws, cid, {"type": "newChatItems", "chatItems": [
                msg_item(61, "groupSnd", {"type": "text", "text": "ping groupe"}, GROUP)]})
        else:
            await self.reply(ws, cid, {"type": "chatCmdError", "chatError": {"type": "error"}})


class PeerMock:
    """Faux « téléphone » : un second démon WebSocket qui enregistre les commandes reçues
    (syntaxe vérifiée hors-ligne sur le binaire 7.1.5) et émet les événements côté pair."""

    def __init__(self, owner=None, idx=0):
        self.clients = set()
        self.seen = []
        self.owner = owner        # pour un pair supplémentaire : le propriétaire du groupe
        self.idx = idx
        self.extras = []          # pour le propriétaire : les pairs supplémentaires
        self.connects = 0

    async def emit(self, resp):
        for c in list(self.clients):
            await c.send(json.dumps({"corrId": None, "resp": resp}))

    async def emit_ping(self):
        await asyncio.sleep(0.2)
        await self.emit({"type": "newChatItems", "chatItems": [msg_item(
            7, "directRcv", {"type": "text", "text": "ping de validation"}, DIRECT)]})

    async def handler(self, ws):
        self.clients.add(ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                cid, cmd = msg["corrId"], msg["cmd"]
                self.seen.append(cmd)
                resp = {"type": "cmdOk"}
                if cmd == "/contacts":
                    resp = {"type": "contactsList", "contacts": [
                        {"contactId": CID, "localDisplayName": "phone"}]}
                elif cmd == "/connect":
                    resp = {"type": "invitation", "connLinkInvitation": {
                        "connFullLink": f"https://smp1.simplex.im/i#link{self.connects}"}}
                    asyncio.create_task(self.emit({"type": "contactConnected", "contact": {
                        "contactId": 21 + self.connects, "localDisplayName": f"extra{self.connects}"}}))
                    self.connects += 1
                elif cmd.startswith("/_join ") and self.owner is not None:
                    asyncio.create_task(self.owner.emit({"type": "joinedGroupMember", "member": {
                        "groupMemberId": 30 + self.idx, "localDisplayName": f"extra{self.idx}"}}))
                elif cmd == "/_members #71":
                    resp = {"type": "groupMembers", "group": {"members": [
                        {"groupMemberId": 1, "localDisplayName": "SimpleX Bridge", "memberRole": "owner"}]}}
                elif cmd.startswith("/_send #71 json ") and getattr(self, "bot", None) is not None:
                    composed = json.loads(cmd.split(" json ", 1)[1])[0]
                    for c in list(self.bot.clients):
                        await c.send(json.dumps({"corrId": None, "resp": {"type": "newChatItems", "chatItems": [
                            mention_item(composed["msgContent"]["text"], composed["mentions"], True)]}}))
                elif cmd.startswith("/_join #7") and getattr(self, "bot", None) is not None:
                    for c in list(self.bot.clients):
                        await c.send(json.dumps({"corrId": None, "resp": {"type": "joinedGroupMember", "groupInfo": {"groupId": int(cmd.split("#")[1])},
                            "member": {"groupMemberId": 4, "localDisplayName": "phone"}}}))
                elif cmd.startswith("/group "):
                    resp = {"type": "groupCreated", "groupInfo": {"groupId": 9, "localDisplayName": "famille"}}
                elif cmd.startswith("/_add "):
                    target = int(cmd.split()[2])
                    if target >= 21 and self.extras:
                        asyncio.create_task(self.extras[target - 21].emit({
                            "type": "receivedGroupInvitation", "groupInfo": {"groupId": 50 + target - 21}}))
                    else:
                        asyncio.create_task(self.emit({"type": "joinedGroupMember", "member": {
                            "groupMemberId": 4, "localDisplayName": "phone"}}))
                await ws.send(json.dumps({"corrId": cid, "resp": resp}))
        except websockets.ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)


async def run_case(name, extra_wait, reject_reaction=False, peer=None, extras=()):
    tmp = tempfile.mkdtemp(prefix="t15t17-")
    inbox = os.path.join(tmp, "received.m4a")
    open(inbox, "wb").write(b"x")
    os.chmod(inbox, 0o644)
    mock = Mock(inbox, reject_reaction)
    mock.peer = peer
    if peer is not None:
        peer.bot = mock
    summary = os.path.join(tmp, "summary.md")
    frames = os.path.join(tmp, "frames.json")
    async with websockets.serve(mock.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        peer_args = []
        peer_server = None
        if peer is not None:
            peer_server = await websockets.serve(peer.handler, "127.0.0.1", 0)
            peer_args = ["--peer-url", f"ws://127.0.0.1:{peer_server.sockets[0].getsockname()[1]}"]
            extra_servers = []
            for x in extras:
                srv = await websockets.serve(x.handler, "127.0.0.1", 0)
                extra_servers.append(srv)
                peer_args += ["--extra-peer-url", f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"]
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", VALIDATE, "--url", f"ws://127.0.0.1:{port}",
            "--timeout", "5", "--incoming-wait", "1", "--contact-wait", "2",
            "--extra-wait", str(extra_wait), "--frames-out", frames, "--summary", summary,
            "--voice-dir", os.path.join(tmp, "v"), *peer_args,
            "--skip", "t07,t08,t09,t13,t14,t11,t06",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "WS_VALIDATE_SETTLE": "0.2", "WS_VALIDATE_PONG": "0.2"})
        out, _ = await asyncio.wait_for(proc.communicate(), 420)
        if peer_server is not None:
            peer_server.close()
            for srv in extra_servers:
                srv.close()
    text = open(summary, encoding="utf-8").read() if os.path.exists(summary) else ""
    status = {}
    for key in ("T15", "T16", "T17", "T18", "T19"):
        m = re.search(rf"\*\*{key} [^\n]*— (PASS|WARN|FAIL)", text)
        status[key] = m.group(1) if m else None
    return status, text, out.decode(errors="replace"), frames, mock


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"ok: {msg}")


async def main():
    st, text, out, frames, mock = await run_case("conforme", extra_wait=3)
    check(st["T15"] == "PASS", f"T15 PASS sur démon conforme ({st}) \n{text}")
    check(st["T16"] in ("PASS", "WARN"), f"T16 PASS/WARN (WARN si ffmpeg absent) : {st['T16']}")
    check("FAIL" != st["T16"] and st["T17"] == "PASS", f"T17 PASS sur démon conforme ({st['T17']})\n{text}")
    check(any(c.startswith(f"/_reaction @{CID} {ITEM} on ") for c in mock.seen), "/_reaction on envoyé")
    check(any(c.startswith(f"/_reaction @{CID} {ITEM} off ") for c in mock.seen), "/_reaction off envoyé")
    check(any(c.startswith(f"/_join #{GID}") for c in mock.seen), "/_join tenté après l'invitation")
    cap = json.load(open(frames, encoding="utf-8"))
    check("t15_reaction_added" in cap and "t17_rename" in cap, "trames observées écrites par --frames-out")

    st, text, *_ = await run_case("rejet", extra_wait=3, reject_reaction=True)
    check(st["T15"] == "FAIL", f"T15 FAIL quand /_reaction est rejeté ({st['T15']})")

    st, text, *_ = await run_case("sans-humain", extra_wait=0)
    check(st["T15"] == "WARN" and st["T17"] == "WARN", f"WARN sans étapes humaines ({st})")
    check(st["T18"] == "WARN", f"T18 WARN sans pair autonome ({st['T18']})")
    check(st["T16"] in ("PASS", "WARN"), f"T16 envoi automatique sans FAIL ({st['T16']})")
    # Pair autonome : sans extra-wait, c'est lui qui joue les étapes humaines.
    peer = PeerMock()
    st, text, out, frames, mock = await run_case("pair", extra_wait=0, peer=peer)
    check(st["T15"] == "PASS" and st["T17"] == "PASS", f"avec le pair autonome : T15/T17 PASS ({st})\n{text}\n{out[-1500:]}")
    check(st["T18"] == "PASS", f"T18 PASS avec le pair autonome ({st['T18']})\n{text}\n{out[-2500:]}")
    for expected in ("/group t18groupe", "/_add #80 7 member", "/_members #80", "/_member role #80 4 observer",
                     "/_member role #80 4 owner", "/gp t18groupe t18groupe2", "/_remove #80 4", "/_leave #80"):
        check(any(c.startswith(expected) for c in mock.seen), f"bot (T18) : {expected}")
    check(any(c == "/_join #70" for c in peer.seen), "pair : accepte l'invitation du bot (/_join #70)")
    check(st["T19"] == "PASS", f"T19 PASS avec le pair autonome ({st['T19']})\n{text}\n{out[-2500:]}")
    check(any(c.startswith("/_send #81 json ") and "@phone" in c and '"mentions":{"phone":4}' in c for c in mock.seen), "bot (T19) : message avec mention du pair")
    check(any(c.startswith("/_send #71 json ") and "@'SimpleX Bridge'" in c for c in peer.seen), "pair (T19) : cite le bot (nom avec espace entre quotes)")
    seen = peer.seen
    check(any(c.startswith(f"/_reaction @{CID} 7 on ") for c in seen), "pair : réaction sur le ping (itemId côté pair)")
    check(any(c.startswith(f"/_send @{CID} json ") and '"type":"voice"' in c for c in seen), "pair : vocal envoyé")
    for expected in ("/group famille", f"/_add #9 {CID} member", f"/_send #9 json ",
                     "/_member role #9 4 admin", "/gp famille famille2"):
        check(any(c.startswith(expected) for c in seen), f"pair : {expected}")
    check(any(c.startswith(f"/_send @{CID} json ") and "pong" in c for c in seen), "pair : réponse au ping (T12)")
    # 3e et 4e participants : arrivée, départ, retrait.
    owner = PeerMock()
    e1, e2 = PeerMock(owner, 0), PeerMock(owner, 1)
    owner.extras = [e1, e2]
    st, text, out, frames, mock = await run_case("extras", extra_wait=0, peer=owner, extras=(e1, e2))
    check(st["T17"] == "PASS", f"T17 PASS avec 3e/4e participants ({st['T17']})\n{text}\n{out[-1500:]}")
    check(owner.seen.count("/connect") == 2, "propriétaire : 2 liens d'invitation pour les pairs supplémentaires")
    check(any(c.startswith("/_add #9 21 member") for c in owner.seen) and
          any(c.startswith("/_add #9 22 member") for c in owner.seen), "propriétaire : /_add des 2 pairs")
    check(any(c.startswith("/_join #50") for c in e1.seen), "pair 3 : /_join de l'invitation")
    check(any(c.startswith("/_leave #50") for c in e1.seen), "pair 3 : /_leave")
    check(any(c.startswith("/_remove #9 31") for c in owner.seen), "propriétaire : /_remove du pair 4 (groupMemberId)")
    cap = json.load(open(frames, encoding="utf-8"))
    check("t17_join" in cap and "t17_leave" in cap and "t17_remove" in cap, "trames join/leave/remove capturées")
    print("TOUT OK")


if __name__ == "__main__":
    asyncio.run(main())
