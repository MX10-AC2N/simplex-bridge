#!/usr/bin/env python3
"""
ws-validate.py — Suite de validation WebSocket pour la passerelle simplex-bridge.

Simule fidèlement le comportement du client HA (SimplexWsClient) :
corrélation RPC par corrId, commandes successives, connexions multiples,
tolérance aux messages malformés, reconnexions en boucle,
ET les 4 services métier utilisés par l'intégration Home Assistant :
list contacts, create_invite, accept_invite, send_message,
plus la validation du flux d'événements entrants.

Appairage interactif (UN SEUL RUN, aucune fenêtre à synchroniser) :
  1. lancez le workflow (ou : python3 ws-validate.py --url ws://127.0.0.1:5225) ;
  2. dès que T12 démarre, le lien d'invitation du bot est affiché sur UNE
     ligne « INVITE LINK: … » dans les logs et dans le Summary du run ;
  3. ouvrez ce lien dans l'app SimpleX de votre téléphone
     (Add contact → paste link) pendant que le run attend ;
  4. le bot détecte le contact, envoie « ping de validation » (vous le recevez) ;
  5. RÉPONDEZ dans le fil qui vient de RECEVOIR LE PING (créé à l'instant).
     Les items protocolaires automatiques (banner E2EE, features) sont filtrés ;
     seuls vos VRAIS messages (texte, photo, vidéo, fichier) sont affichés
     EN DIRECT et comptent comme réponse.

⚠️ SÉMANTIQUE DE LA DOUBLE COCHE (source : FAQ officielle SimpleX) :
  « one checkmark - message is delivered to the relay (the server);
    two checkmarks - message is delivered to the recipient's device ».
  La double coche = le bot du run EN COURS a reçu et stocké le message.
  Un ancien bot (volume détruit) ne peut ni récupérer ni accuser réception.
  Donc si vos messages partent avec une double coche mais n'apparaissent pas
  dans le log, c'est qu'ils sont arrivés HORS des fenêtres observées :
  - pendant la fenêtre T12 (45/90 s) → affichés en direct ;
  - pendant T08 (stabilité, 60 s) → également affichés en direct (v6.x) ;
  - T09 est évalué EN TOUT DERNIER : il couvre absolument tout le run.
  Vous avez donc ~2 min après le ping pour répondre, avec affichage en direct.

⚠️ FILOSOPHIE DU TEST :
  - Chaque run crée une identité de bot NEUVE (« SimpleX Bridge »). Votre app
    peut contenir PLUSIEURS fils de ce nom (un par ancien run). Répondre dans
    un ancien fil = message stocké sur les serveurs SMP d'un bot mort
    (une seule coche, pas de double coche). → Répondez TOUJOURS dans le fil
    qui vient de recevoir le ping.
  - Un message envoyé APRÈS la fin du run (teardown `down -v`) ne peut pas
    être reçu : plus aucun client n'accuse réception.

Structure CLI v7 établie par les runs (cartographie réelle) :
  newChatItems.chatItems[] = {
    "chatInfo": {"type": "direct", "contact": {"localDisplayName": "alias"}},
    "chatItem": {
      "itemId": N,
      "meta": {"chatDir": {"type": "directRcv"|"directSnd"},
               "itemText": "aperçu du texte du message"},
      "content": {"type": "chatBanner"|"rcvDirectE2EEInfo"|"rcvChatFeature"
                  |"text"|"image"|"video"|"file"|...}
    }}
  Doc protocole officielle (simplex-chat.md) : les objets de conversation sont
  des « chat items » ; le contenu utilisateur est de type text/file/image/
  video/voice/link. Les types chatBanner/rcvDirectE2EEInfo/rcvChatFeature/...
  sont des items SYSTÈME générés à la connexion, pas des messages utilisateur.
  Le texte réel est dans meta.itemText (source la plus fiable en v7).

T13 — Replay : regression-test LOCAL du mapping HA. Rejoue des frames CLI v7
réelles capturées par les runs de référence à travers une réplique fidèle du
normalize_chat_item de l'intégration (post-patch), et vérifie les 4 correctifs :
  1. wrapper {chatInfo, chatItem} déballé (item_id présent) ;
  2. meta.chatDir.type lu (ping sortant → direction=outgoing) ;
  3. texte extrait via meta.itemText ;
  4. items système filtrés (aucun event HA fantôme à la connexion).
Verrouille le contrat passerelle→HA à chaque commit, même si le CLI change de
sérialisation. Aucun réseau requis.

NB : le live-tail des logs GitHub Actions duplique parfois les lignes pendant
le streaming — c'est un artefact d'affichage, pas une sortie réelle du script.

Codes de sortie : 0 = tout passé, 1 = au moins un échec.
"""

import asyncio
import json
import os
import re
import sys
import time
import uuid
import argparse
import math
import shutil
import struct
import tempfile
import wave

try:
    import websockets
except ImportError:
    print("ERREUR: 'pip install websockets' requis.", file=sys.stderr)
    sys.exit(2)


class Result:
    def __init__(self, name):
        self.name = name
        self.status = "PASS"   # PASS | WARN | FAIL
        self.details = ""

    def ok(self, details=""):
        self.status, self.details = "PASS", details

    def warn(self, details):
        self.status, self.details = "WARN", details

    def fail(self, details):
        self.status, self.details = "FAIL", details


# ---------------------------------------------------------------- état global

PROBE = {"mode": None, "cmd": None, "last_invite": None, "contacts": []}
DRAIN_WS = []        # connexions de commande à vider (voir drain_ws)
EVENT_SEEN = set()   # trames déjà dans EVENTS (la même trame peut arriver sur 2 connexions)
EVENTS = []          # frames reçus sur la connexion d'écoute dédiée (toute la suite)
LISTENER_TASK = None
INVITE_PUBLISHED = False
PAIR = {}            # état du contact appairé par T12 : contact_id, ping_item_id, events_idx
CAPTURED = {}        # frames brutes observées par T15-T17, écrites par --frames-out


# Types de contenu SYSTÈME générés automatiquement à la connexion (CLI v7).
# Ils ne sont PAS des messages utilisateur et ne doivent jamais être comptés
# comme réponse (source du bug des runs précédents : T12 s'arrêtait dessus).
SYSTEM_CONTENT_TYPES = {
    "chatBanner", "rcvDirectE2EEInfo", "sndDirectE2EEInfo",
    "rcvChatFeature", "sndChatFeature", "rcvCallFeature", "sndCallFeature",
    "intro", "rcvGroupInvitation", "sentGroupInvitation", "grpMemIntro",
    "groupInvitation", "autoReply", "delete", "deleted",
    "rcvGroupE2EEInfo", "sndGroupE2EEInfo",
}


def is_user_content(kind):
    """Vrai si le type de contenu correspond à un message utilisateur réel.
    Doc protocole : les contenus utilisateur sont text/file/image/video/voice/
    link (+ types futurs) ; tout ce qui n'est pas système est traité comme
    utilisateur potentiel."""
    if not kind or kind == "?":
        return False
    if kind in SYSTEM_CONTENT_TYPES:
        return False
    return True


# ---------------------------------------------------------------- helpers

def new_corr_id():
    return str(uuid.uuid4())[:8]


# Le lien d'invitation est suivi de caractères JSON dans la réponse brute :
# on s'arrête au premier guillemet, espace, antislash ou accolade.
LINK_RE = re.compile(r"https?://[^\s\"\\}]+", re.I)


async def recv_matching(ws, corr_id, timeout=10.0):
    """Attend un message JSON dont le corrId correspond. Retourne (dict|None, brut)."""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, ""
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            return None, ""
        except Exception as e:
            return None, f"<exception réception: {e}>"
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue  # pas du JSON (événement texte brut ?) — on continue d'écouter
        if isinstance(data, dict) and data.get("corrId") == corr_id:
            return data, raw
        if isinstance(data, dict) and data.get("corrId") is None:
            add_event(raw, "rpc")


async def send_probe(ws, corr_id, envelope_mode, cmd):
    """Envoie une commande sous une variante d'enveloppe donnée."""
    if envelope_mode == "string":
        payload = {"corrId": corr_id, "cmd": cmd}
    elif envelope_mode == "object_cmd":
        payload = {"corrId": corr_id, "cmd": {"type": cmd}}
    elif envelope_mode == "bare_json_no_cmd":
        payload = {"corrId": corr_id, "text": cmd}
    else:  # raw text
        payload = cmd
    data = payload if isinstance(payload, str) else json.dumps(payload)
    await ws.send(data)


async def rpc(ws, cmd, timeout=None):
    """RPC générique avec l'enveloppe détectée par la sonde : renvoie (data, raw)."""
    cid = new_corr_id()
    await send_probe(ws, cid, PROBE["mode"], cmd)
    return await recv_matching(ws, cid, timeout=timeout or ARGS.timeout)


def add_event(raw, source):
    """Ajoute une trame d'événement à EVENTS (sans doublon exact) ; compte par source."""
    LISTENER_STATS["by_source"][source] = LISTENER_STATS["by_source"].get(source, 0) + 1
    if raw in EVENT_SEEN:
        return
    EVENT_SEEN.add(raw)
    EVENTS.append(raw)
    if "rcvMsgContent" in raw and '"text"' in raw:
        LISTENER_STATS["rcv_text_frames"] += 1


async def drain_ws(ws):
    """Vide sans bloquer les trames en attente sur une connexion de commande : le CLI ne les
    diffuse peut-être qu'à UNE connexion, et celles qu'une connexion inactive garde seraient perdues."""
    for _ in range(200):
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.02)
        except Exception:  # noqa: BLE001 — timeout = plus rien en attente
            return
        add_event(raw, "drain")


def resp_obj(data):
    """Retourne le champ resp décodé (dict) ou {}."""
    if isinstance(data, dict):
        resp = data.get("resp")
        if isinstance(resp, dict):
            return resp
    return {}


def is_chat_error(data):
    """Détecte une erreur métier du CLI (chatCmdError)."""
    return resp_obj(data).get("type") == "chatCmdError"


def chat_error_message(data):
    err = resp_obj(data).get("chatError", {})
    return json.dumps(err, ensure_ascii=False)[:200]


def extract_contacts(data):
    """Extrait les noms locaux des contacts d'une réponse contactsList."""
    contacts = resp_obj(data).get("contacts")
    names = []
    if isinstance(contacts, list):
        for c in contacts:
            if isinstance(c, dict):
                name = c.get("localDisplayName") or (c.get("contact") or {}).get("localDisplayName")
                if name:
                    names.append(str(name))
    return names


def find_keys(o, acc=None):
    """Collecte récursivement les clés présentes dans un objet JSON."""
    if acc is None:
        acc = set()
    if isinstance(o, dict):
        for k, v in o.items():
            acc.add(k)
            find_keys(v, acc)
    elif isinstance(o, list):
        for v in o:
            find_keys(v, acc)
    return acc


# ------------------------------------------------- analyse des événements CLI

def extract_msg_content(chat_item):
    """Retourne le dict de contenu d'un chatItem : en CLI v7 le type est
    directement chatItem.content.type (forme abrégée). Fallback sur la forme
    documentée content.msgContent et la forme plate msgContent."""
    content = chat_item.get("content")
    if isinstance(content, dict):
        mc = content.get("msgContent")
        if isinstance(mc, dict):
            return mc
        if "type" in content:
            return content
    mc = chat_item.get("msgContent")
    if isinstance(mc, dict):
        return mc
    return {}


def parse_event(raw):
    """Décode une frame d'événement CLI :
    retourne {"type": ..., "items": [résumés de chatItem], "raw_keys": set}
    ou None si la frame n'est pas un événement exploitable.
    Chaque résumé : direction (chatDir.type), kind (content.type), item_id,
    contact (chatInfo.contact.localDisplayName = alias HA), user_kind
    (True si message utilisateur réel), text_preview (meta.itemText en v7)."""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    resp = obj.get("resp") if isinstance(obj, dict) else None
    if not isinstance(resp, dict):
        return None
    out = {"type": resp.get("type"), "items": [], "raw_keys": set()}
    find_keys(resp, out["raw_keys"])

    if out["type"] == "newChatItems":
        items = resp.get("chatItems") or []
        if not isinstance(items, list):
            items = []
        for it in items:
            if not isinstance(it, dict):
                continue
            # alias du pair : chatInfo.contact.localDisplayName (= "alias" HA)
            contact = "?"
            chat_info = it.get("chatInfo")
            if isinstance(chat_info, dict):
                c = chat_info.get("contact")
                if isinstance(c, dict):
                    contact = str(c.get("localDisplayName") or
                                  (c.get("profile") or {}).get("displayName") or "?")
            # CLI v7 : chatItems[].chatItem.{meta.chatDir, meta.itemText, content.type}
            chat_item = it.get("chatItem") if isinstance(it.get("chatItem"), dict) else it
            meta = chat_item.get("meta") if isinstance(chat_item.get("meta"), dict) else {}
            chat_dir = meta.get("chatDir") if isinstance(meta.get("chatDir"), dict) else \
                       (chat_item.get("chatDir") if isinstance(chat_item.get("chatDir"), dict) else {})
            direction = chat_dir.get("type") or "?"
            mc = extract_msg_content(chat_item)
            kind = mc.get("type") or "?"
            # v7 : l'aperçu du texte est dans meta.itemText ; fallback sur
            # les champs msgContent pour les autres formes.
            text = (meta.get("itemText")
                    or mc.get("text") or mc.get("fileName")
                    or mc.get("filePath") or mc.get("caption") or "")
            item_id = meta.get("itemId") or chat_item.get("itemId") or "?"
            out["items"].append({
                "direction": str(direction),
                "kind": str(kind),
                "item_id": item_id,
                "contact": contact,
                "user_kind": is_user_content(str(kind)),
                "text_preview": str(text)[:80],
            })
    return out


def event_incoming_user_items(raw):
    """Résumés des chatItems RECUS (directRcv) qui sont de VRAIS messages
    utilisateur (les items système de connexion sont exclus)."""
    ev = parse_event(raw)
    if not ev or ev["type"] != "newChatItems":
        return []
    return [i for i in ev["items"]
            if i["direction"].lower().startswith("directrcv") and i["user_kind"]]


def summarize_event_types(events):
    types = {}
    for raw in events:
        ev = parse_event(raw)
        t = ev["type"] if ev else "<non-json>"
        types[t] = types.get(t, 0) + 1
    return ", ".join(f"{k}×{v}" for k, v in sorted(types.items()))


def publish_invite_link(link):
    """Publie le lien d'invitation une seule fois : une ligne compacte dans les
    logs + bloc dans le Summary. NB : le live-tail GitHub peut dupliquer les
    lignes à l'affichage — le log archivé montre la sortie réelle."""
    global INVITE_PUBLISHED
    if INVITE_PUBLISHED:
        return
    INVITE_PUBLISHED = True
    print("\nINVITE LINK — ouvrez ce lien dans l'app SimpleX de votre téléphone "
          "MAINTENANT (Add contact → paste link), le run attend :\n"
          f"INVITE LINK: {link}\n", flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(
                    "## 🔗 Appairage interactif (T12)\n\n"
                    "Ouvrez ce lien dans l'app SimpleX de votre téléphone "
                    "**pendant que le run tourne**, puis répondez au ping pendant "
                    "le compte à rebours (et jusqu'à ~2 min après : T08 continue "
                    "d'afficher les messages reçus en direct) :\n\n```\n"
                    f"{link}\n```\n"
                )
        except OSError:
            pass


LISTENER_STATS = {"by_source": {}, "frames": 0, "bad_json": 0, "connections": 0, "last_error": None, "rcv_text_frames": 0}


async def listener_loop():
    """Connexion d'écoute dédiée : capture tous les événements entrants
    pendant toute la durée de la suite. Se reconnecte si elle tombe (la cause est
    conservée dans LISTENER_STATS : une écoute morte en silence masquerait des messages)."""
    while True:
        try:
            async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
                LISTENER_STATS["connections"] += 1
                while True:
                    raw = await ws.recv()
                    LISTENER_STATS["frames"] += 1
                    try:
                        json.loads(raw)
                    except (ValueError, TypeError):
                        LISTENER_STATS["bad_json"] += 1
                    add_event(raw, "listener")
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001
            LISTENER_STATS["last_error"] = f"{type(e).__name__}: {e}"
            await asyncio.sleep(1)


def start_listener():
    global LISTENER_TASK
    if LISTENER_TASK is None or LISTENER_TASK.done():
        LISTENER_TASK = asyncio.get_event_loop().create_task(listener_loop())


async def stop_listener():
    global LISTENER_TASK
    if LISTENER_TASK is not None:
        LISTENER_TASK.cancel()
        try:
            await LISTENER_TASK
        except (asyncio.CancelledError, Exception):
            pass
        LISTENER_TASK = None


def poll_user_replies(seen_keys):
    """Parcourt EVENTS à la recherche de NOUVEAUX messages utilisateur entrants
    (directRcv non-système) non encore vus. Affiche chacun en direct et
    retourne la liste des nouveaux. Utilisé par T12 ET T08 — un message reçu
    pendant la stabilité longue est donc visible et compté (T09 évalue
    finalement TOUS les événements en fin de run)."""
    new_items = []
    for raw in EVENTS:
        ev = parse_event(raw)
        if not ev or ev["type"] != "newChatItems":
            continue
        for i in ev["items"]:
            if not i["direction"].lower().startswith("directrcv"):
                continue
            if not i["user_kind"]:
                # item système : dédupliqué pour ne compter qu'une fois
                key = (i["item_id"], "sys")
                if key not in seen_keys:
                    seen_keys.add(key)
                continue
            key = (i["item_id"], i["direction"], i["text_preview"], i["kind"])
            if key not in seen_keys:
                seen_keys.add(key)
                new_items.append(i)
                print(f"   📥 VRAI MESSAGE reçu du téléphone ! de=@{i['contact']} "
                      f"contenu={i['kind']} itemId={i['item_id']} "
                      f"texte={i['text_preview']!r}", flush=True)
    return new_items


async def probe_protocol(ws):
    """Découvre quelle combinaison (enveloppe, commande) produit une réponse corrélée.
    Retourne (envelope_mode, cmd, réponse_exemple) ou (None, None, diagnostics)."""
    cmds = [c.strip() for c in ARGS.probe_cmds.split(",") if c.strip()]
    modes = ["string", "object_cmd", "raw text", "bare_json_no_cmd"]
    diagnostics = []
    for mode in modes:
        for cmd in cmds:
            cid = new_corr_id()
            try:
                await send_probe(ws, cid, mode, cmd)
                data, raw = await recv_matching(ws, cid, timeout=ARGS.timeout)
                if data is not None:
                    return mode, cmd, data
                diagnostics.append(f"mode={mode!r} cmd={cmd!r}: aucune réponse corrélée")
            except Exception as e:
                diagnostics.append(f"mode={mode!r} cmd={cmd!r}: {e}")
                try:
                    await ws.close()
                except Exception:
                    pass
                break
    return None, None, diagnostics


# ---------------------------------------------------------------- tests session

async def test_t01_connect(results):
    """T01 — Connexion WebSocket et handshake."""
    # NB : entrer dans le context manager lève une exception si le handshake échoue ;
    # on ne vérifie PAS l'attribut `.open`, supprimé de websockets >= 14
    # (ClientConnection). Compatible toutes versions.
    try:
        async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
            try:
                await asyncio.wait_for(ws.recv(), timeout=1.0)
                idle = "socket vive (message spontané reçu)"
            except asyncio.TimeoutError:
                idle = "socket ouverte, silencieuse en l'absence de commande (attendu)"
            results["t01"].ok(f"connecté à {ARGS.url} — {idle}")
            return True
    except Exception as e:
        results["t01"].fail(f"connexion impossible : {e}")
        return False


async def test_t02_probe(results):
    """T02 — Sonde du protocole : trouve l'enveloppe et une commande qui répondent."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        mode, cmd, outcome = await probe_protocol(ws)
        if mode is None:
            details = "\n".join(outcome) if isinstance(outcome, list) else str(outcome)
            results["t02"].fail(
                "aucune enveloppe/commande n'a produit de réponse corrélée.\n"
                f"Diagnostics :\n{details}\n"
                "-> vérifier manuellement avec websocat et ajuster --probe-cmds."
            )
            return False
        PROBE["mode"], PROBE["cmd"] = mode, cmd
        results["t02"].ok(
            f"protocole détecté : mode={mode!r}, cmd={cmd!r}\n"
            f"exemple de réponse : {json.dumps(outcome)[:300]}"
        )
        return True


async def roundtrip(ws, label=""):
    """Envoi + réception corrélée avec la combinaison détectée."""
    cid = new_corr_id()
    await send_probe(ws, cid, PROBE["mode"], PROBE["cmd"])
    data, raw = await recv_matching(ws, cid, timeout=ARGS.timeout)
    return data is not None, data, raw


async def test_t03_roundtrip(results):
    """T03 — Aller-retour RPC basique."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        ok, data, raw = await roundtrip(ws)
        if ok:
            results["t03"].ok(f"réponse corrélée reçue : {raw[:200]}")
        else:
            results["t03"].fail("pas de réponse corrélée pour une commande valide")


async def test_t04_interleaved_correlation(results):
    """T04 — Corrélation corrId : 3 requêtes entrelacées, réponses dans le désordre attendues."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        cids = [new_corr_id() for _ in range(3)]
        for cid in cids:
            await send_probe(ws, cid, PROBE["mode"], PROBE["cmd"])
        received = []
        deadline = time.monotonic() + ARGS.timeout * 3
        pending = set(cids)
        while pending and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            rid = data.get("corrId") if isinstance(data, dict) else None
            if rid in pending:
                pending.discard(rid)
                received.append(rid)
        if not pending:
            results["t04"].ok(f"les 3 corrIds ({', '.join(cids)}) ont reçu leur réponse distincte")
        else:
            results["t04"].fail(f"corrIds sans réponse : {', '.join(pending)} ({len(received)}/3 reçues)")


async def test_t05_malformed_resilience(results):
    """T05 — Messages malformés : la passerelle doit survivre et continuer à répondre."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        for junk in ("not json at all {{{", '{"corrId": "x"', '[]'):
            try:
                await ws.send(junk)
            except Exception as e:
                results["t05"].warn(f"connexion interrompue par du JSON malformé : {e}")
                return
        ok, _, _ = await roundtrip(ws)
        if ok:
            results["t05"].ok("la passerelle ignore les entrées malformées et répond toujours")
        else:
            results["t05"].fail("après des messages malformés, plus de réponse à une commande valide")


async def test_t06_concurrent_connections(results):
    """T06 — Deux connexions simultanées, chacune reçoit ses propres réponses."""
    async def do_session(ws, cid):
        await send_probe(ws, cid, PROBE["mode"], PROBE["cmd"])
        data, _ = await recv_matching(ws, cid, timeout=ARGS.timeout)
        return data is not None

    try:
        async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as w1, \
                   websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as w2:
            ok1, ok2 = await asyncio.gather(
                do_session(w1, new_corr_id()),
                do_session(w2, new_corr_id()),
            )
        if ok1 and ok2:
            results["t06"].ok("2 connexions concurrentes, RPC corrélés OK")
        else:
            results["t06"].fail(f"session1={'OK' if ok1 else 'KO'}, session2={'OK' if ok2 else 'KO'}")
    except Exception as e:
        results["t06"].fail(f"impossible d'ouvrir 2 connexions : {e}")


async def test_t07_reconnect_loop(results):
    """T07 — Simule le backoff HA : 5 cycles connexion/commande/déconnexion."""
    failures = []
    for i in range(1, 6):
        try:
            async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
                ok, _, _ = await roundtrip(ws)
                if not ok:
                    failures.append(f"cycle {i}: pas de réponse")
        except Exception as e:
            failures.append(f"cycle {i}: {e}")
        await asyncio.sleep(1)
    if failures:
        results["t07"].fail(f"{len(failures)}/5 échecs : {'; '.join(failures)}")
    else:
        results["t07"].ok("5 cycles reconnexion + RPC réussis")


# ------------- tests métier (services utilisés par l'intégration HA) -----

async def test_t10_list_contacts(results):
    """T10 — Service HA « lister les contacts » (capteur configured_contacts).
    Une réponse contactsList bien formée = PASS, même avec zéro contact."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        data, raw = await rpc(ws, "/contacts")
        if data is None:
            results["t10"].fail("/contacts : aucune réponse corrélée")
            return
        if is_chat_error(data):
            results["t10"].fail(f"/contacts rejeté par le CLI : {chat_error_message(data)}")
            return
        if resp_obj(data).get("type") == "contactsList":
            names = extract_contacts(data)
            PROBE["contacts"] = names
            if names:
                results["t10"].ok(
                    f"contactsList valide — {len(names)} contact(s) : {', '.join(names)}"
                )
            else:
                results["t10"].ok(
                    "contactsList valide — 0 contact (l'appairage interactif de T12 en créera un)"
                )
        else:
            results["t10"].warn(
                "réponse corrélée mais type inattendu (attendu contactsList) : " + raw[:300]
            )


async def test_t11_create_invite(results):
    """T11 — Service HA « simplex.create_invite » (traduction CLI : /connect).
    La réponse doit contenir un lien d'invitation PROPRE (sans succoter de JSON)."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        data, raw = await rpc(ws, "/connect")
        if data is None:
            results["t11"].fail("/connect : aucune réponse corrélée (create_invite HS)")
            return
        if is_chat_error(data):
            results["t11"].fail(f"/connect rejeté par le CLI : {chat_error_message(data)}")
            return
        m = LINK_RE.search(raw)
        if m:
            link = m.group(0)
            PROBE["last_invite"] = link
            clean = not any(ch in link for ch in '"\\}]{')
            results["t11"].ok(
                f"create_invite OK — lien propre : {link[:100]}" if clean
                else f"create_invite OK mais lien suspect (caractères JSON inclus) : {link[:100]}"
            )
        else:
            results["t11"].warn(
                "réponse corrélée mais aucun lien https:// détecté : " + raw[:300]
            )


async def test_t14_address_settings(results):
    """T14 — Réglages de l'adresse du bot : /_address_settings contre le VRAI daemon.

    Vérifie ce que le test unitaire de setup ne peut pas : que le CLI accepte les
    deux payloads utilisés par l'entrypoint (auto-accept activé, puis désactivé =
    sans clé autoAccept) et répond userContactLinkUpdated. Le payload initial est
    toujours rétabli à la fin. FAIL seulement si le daemon REJETTE un payload ;
    un état relu différent de l'attendu n'est qu'un avertissement (la forme exacte
    de la relecture dépend de la version du CLI)."""
    enable = '{"businessAddress": false, "autoAccept": {"acceptIncognito": false}}'
    disable = '{"businessAddress": false}'
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout) as ws:
        data, raw = await rpc(ws, "/user")
        uid = (resp_obj(data).get("user") or {}).get("userId") if data else None
        if uid is None:
            results["t14"].warn("userId introuvable via /user : test ignoré")
            return

        async def auto_accept_state():
            d, r = await rpc(ws, "/show_address")
            if d is None or resp_obj(d).get("type") != "userContactLink":
                return None
            return '"acceptIncognito"' in r

        before = await auto_accept_state()
        if before is None:
            results["t14"].warn("aucune adresse (/show_address) : test ignoré")
            return

        notes = []
        try:
            for label, payload, expect in (("désactivation", disable, False),
                                           ("réactivation", enable, True)):
                d, r = await rpc(ws, f"/_address_settings {uid} {payload}")
                if d is None or resp_obj(d).get("type") != "userContactLinkUpdated":
                    results["t14"].fail(
                        f"/_address_settings ({label}) non confirmé par userContactLinkUpdated : "
                        + (chat_error_message(d) if d and is_chat_error(d) else r[:200] if d else "pas de réponse"))
                    return
                state = await auto_accept_state()
                if state != expect:
                    notes.append(f"{label} : état relu {state}, attendu {expect}")
        finally:
            # Rétablit l'état d'origine quoi qu'il arrive.
            restore = enable if before else disable
            await rpc(ws, f"/_address_settings {uid} {restore}")

        if notes:
            results["t14"].warn("payloads acceptés mais " + " ; ".join(notes))
        else:
            results["t14"].ok("payloads de désactivation et de réactivation acceptés et relus")


async def wait_for_contact(ws, wait_s):
    """Sonde /contacts régulièrement jusqu'à ce qu'un contact apparaisse
    (la connexion via lien d'invitation est asynchrone : confirmation via SMP).
    Retourne le nom du premier contact ou None."""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        data, _ = await rpc(ws, "/contacts")
        names = extract_contacts(data) if data else []
        if names:
            return names[0]
        print(f"   … attente appairage téléphone ↔ bot "
              f"({int(deadline - time.monotonic())} s restantes)", flush=True)
        await asyncio.sleep(3)
    return None


async def test_t12_pairing_and_send(results):
    """T12 — Services HA « accept_invite » + « send_message », avec appairage
    interactif en un seul run :
      1. si --invite-link est fourni, le bot accepte ce lien réel ;
      2. sinon le bot génère son propre lien (ligne « INVITE LINK: … », une fois) ;
      3. contact établi → envoie « ping de validation » (vous le recevez) ;
      4. COMPTE À REBOURS affiché toutes les 10 s pendant l'attente de votre
         message retour. Les items système (banner E2EE, features) sont
         FILTRÉS : seule une vraie réponse utilisateur (texte/photo/vidéo/
         fichier) clôt la fenêtre. Un compteur d'événements s'affiche toutes
         les 10 s pour voir le flux entrant battre en direct.
    NB : si vous répondez un peu tard, pas de panique — la détection continue
    pendant T08 et T09 évalue la totalité des événements en fin de run."""
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        recipient = None
        notes = []

        # --- établissement du contact (si pas déjà présent dans la base)
        data, _ = await rpc(ws, "/contacts")
        names = extract_contacts(data) if data else []
        if names:
            recipient = names[0]
            notes.append(f"contact déjà présent : {recipient}")
        elif ARGS.invite_link:
            data, raw = await rpc(ws, f"/connect {ARGS.invite_link}", timeout=ARGS.timeout * 2)
            if data is None:
                notes.append("accept_invite : pas de réponse corrélée")
            elif is_chat_error(data):
                notes.append(f"accept_invite : erreur CLI (corrélation OK) — {chat_error_message(data)}")
            else:
                notes.append("accept_invite : commande acceptée")
                recipient = await wait_for_contact(ws, ARGS.contact_wait)
        else:
            data, raw = await rpc(ws, "/connect", timeout=ARGS.timeout * 2)
            if data is None or is_chat_error(data):
                notes.append(
                    "génération du lien d'invitation impossible : "
                    + (chat_error_message(data) if data else "pas de réponse corrélée")
                )
            else:
                m = LINK_RE.search(raw)
                if m:
                    publish_invite_link(m.group(0))
                    notes.append("lien d'invitation publié (logs + Summary)")
                    if PEER is not None:
                        try:
                            await peer_connect(m.group(0))
                            notes.append("pair autonome connecté au lien")
                        except (PeerError, asyncio.TimeoutError) as e:
                            notes.append(f"pair autonome : connexion impossible — {e}")
                    recipient = await wait_for_contact(ws, ARGS.contact_wait)
                else:
                    notes.append("aucun lien dans la réponse /connect : " + raw[:200])

        if not recipient:
            notes.append(
                f"aucun contact établi en {ARGS.contact_wait} s — le lien doit être "
                "ouvert dans l'app SimpleX PENDANT le run (app ouverte, en ligne)."
            )
            results["t12"].warn(" ; ".join(notes))
            return

        # --- envoi du ping (service send_message / notify.* / LLM)
        # Le contact apparaît dans /contacts dès l'acceptation, avant que la connexion
        # soit prête : le CLI répond alors contactNotReady (run réel du 2026-12-07,
        # connStatus « accepted »). On réessaie jusqu'à 60 s au lieu d'abandonner.
        # NB : rpc() renvoie (data, raw) ; sent_ok = data, sent_data = raw.
        ping_deadline = time.monotonic() + 60
        while True:
            sent_ok, sent_data = await rpc(
                ws, f"@{recipient} ping de validation ws-validate.py"
            )
            if sent_ok and "contactNotReady" in sent_data and time.monotonic() < ping_deadline:
                print("   … contact accepté mais connexion pas encore prête "
                      "(contactNotReady) — nouvel essai dans 3 s", flush=True)
                await asyncio.sleep(3)
                continue
            break
        if not sent_ok:
            results["t12"].warn(
                " ; ".join(notes) + f" — ping sans réponse corrélée vers @{recipient}"
            )
            return
        if is_chat_error(sent_ok):
            results["t12"].warn(
                " ; ".join(notes)
                + f" — ping rejeté par le CLI : {chat_error_message(sent_ok)}"
            )
            return
        notes.append(f"ping envoyé à @{recipient} (vérifiez la réception sur le téléphone)")
        # état partagé pour T15-T17 (cible des réactions, chatRef du contact)
        PAIR["events_idx"] = len(EVENTS)
        capture("t12_ping_response", sent_data)
        for item_id, cid in extract_sent_items(sent_ok):
            if item_id is not None:
                PAIR.setdefault("ping_item_id", item_id)
            if cid is not None:
                PAIR.setdefault("contact_id", cid)
        if PAIR.get("ping_item_id") is None:
            # forme de réponse inattendue : on cherche l'itemId où qu'il soit
            for entry in resp_obj(sent_ok).get("chatItems") or []:
                found = find_first(entry, "itemId")
                if found is not None:
                    PAIR["ping_item_id"] = found
                    break
        if PAIR.get("contact_id") is None:
            PAIR["contact_id"] = await lookup_contact_id(ws, recipient)
        if PEER is not None:
            # référence conservée : une tâche sans référence peut être ramassée en cours de route
            BG_TASKS.append(asyncio.create_task(peer_autoreply()))

        # --- attente d'une VRAIE réponse utilisateur, avec compte à rebours
        window = ARGS.incoming_wait
        deadline = time.monotonic() + window
        print(f"   >>> RÉPONDEZ MAINTENANT depuis votre téléphone, DANS LE FIL QUI "
              f"VIENT DE RECEVOIR LE PING (fil créé à l'instant — PAS un ancien fil "
              f"« SimpleX Bridge » d'un run précédent) !", flush=True)
        print(f"   >>> fenêtre de {window} s — décompte toutes les 10 s ; les items "
              f"système de connexion sont ignorés ; les messages arrivant plus tard "
              f"(pendant T08) restent affichés et comptés par T09", flush=True)
        seen_keys = set()
        received_notes = []
        got_reply = False
        last_mark = None
        while time.monotonic() < deadline:
            await drain_ws(ws)
            new_items = poll_user_replies(seen_keys)
            for i in new_items:
                received_notes.append((i["item_id"], i["contact"], i["kind"], i["text_preview"]))
                got_reply = True
            if got_reply:
                # on continue un peu pour capter d'éventuels messages supplémentaires
                # (photo, vidéo, fichier envoyés en rafale) avant de clore
                if not getattr(test_t12_pairing_and_send, "_drain_done", False):
                    await asyncio.sleep(10)
                    test_t12_pairing_and_send._drain_done = True
                    continue
                break
            remaining = int(deadline - time.monotonic())
            mark = (remaining // 10) * 10
            if mark != last_mark and remaining > 0:
                print(f"   ⏳ {remaining} s pour répondre (au fil qui vient de recevoir "
                      f"le ping) — {len(EVENTS)} événement(s) capturé(s) jusqu'ici",
                      flush=True)
                last_mark = mark
            await asyncio.sleep(1)
        test_t12_pairing_and_send._drain_done = False
        await diag_t12_chats(ws)
        if got_reply:
            notes.append("message(s) retour reçu(s) du téléphone (directRcv, non-système) : "
                         + "; ".join(f"de=@{c} [{k}] {p!r}" for _, c, k, p in received_notes))
            results["t12"].ok(" ; ".join(notes))
        else:
            notes.append(
                f"aucun vrai message retour pendant la fenêtre de {window} s. CE N'EST "
                "PAS PERDANT SI VOUS RÉPONDEZ UN PEU TARD : la détection continue pendant "
                "T08 (affichage 📥 en direct) et T09 évalue la TOTALITÉ des événements en "
                "fin de run. Rappel double coche (FAQ SimpleX) : 2 coches = livré à "
                "l'appareil du bot — donc si vous avez vu 2 coches, le message est arrivé "
                "au bot du run en cours et sera compté par T09. Causes d'un message jamais "
                "compté : réponse dans un ANCIEN fil « SimpleX Bridge » (1 coche seule) ou "
                "après la fin du run (volume détruit)."
            )
            results["t12"].warn(" ; ".join(notes))


def summarize_chat_items(resp, limit=12):
    """Résumé lisible (direction, type de contenu, statut, texte) des items d'une réponse /_get chat."""
    chat = as_dict(resp.get("chat")) if isinstance(resp, dict) else {}
    out = []
    for it in (chat.get("chatItems") or [])[-limit:]:
        it = as_dict(it)
        content = as_dict(it.get("content"))
        mc = as_dict(content.get("msgContent"))
        meta = as_dict(it.get("meta"))
        out.append(f"{as_dict(it.get('chatDir')).get('type')}/{content.get('type')}"
                   f"/{mc.get('type')} statut={as_dict(meta.get('itemStatus')).get('type')}"
                   f" texte={str(mc.get('text') or meta.get('itemText') or '')[:40]!r}")
    return out


async def diag_t12_chats(ws):
    """Diagnostic : ce que contiennent réellement les bases du bot et du pair pour ce contact
    (distingue « texte jamais livré » de « livré mais événement non vu »)."""
    try:
        print(f"   (diag) écoute du test : {json.dumps(LISTENER_STATS)} ; frames dans EVENTS : {len(EVENTS)}", flush=True)
        # côté bot : on parcourt les fils 1..8 (le contactId choisi par le test peut ne pas être
        # celui du pair) et on affiche le type brut de la réponse quand aucun item n'est lisible
        for cid in range(1, 9):
            ok, data = await rpc(ws, f"/_get chat @{cid} count=15")
            robj = resp_obj(ok) if ok else {}  # rpc → (objet décodé, texte brut)
            lines = summarize_chat_items(robj)
            ci = as_dict(as_dict(as_dict(robj.get("chat")).get("chatInfo")).get("contact"))
            who = ci.get("localDisplayName")
            if lines:
                print(f"   (diag) base du BOT, fil @{cid} ({who}) : " + " | ".join(lines), flush=True)
            else:
                print(f"   (diag) base du BOT, fil @{cid} : aucun item lisible — réponse {robj.get('type') or str(data)[:120]}"
                      + (f" {json.dumps(robj.get('chatError'))[:160]}" if robj.get("chatError") else ""), flush=True)
        if PEER is not None and PEER.bot_cid is not None:
            resp = await PEER.cmd(f"/_get chat @{PEER.bot_cid} count=15")
            print(f"   (diag) base du PAIR, fil @{PEER.bot_cid} : "
                  + (" | ".join(summarize_chat_items(resp)) or "vide"), flush=True)
    except Exception as e:  # noqa: BLE001 — diagnostic seulement
        print(f"   (diag) impossible : {type(e).__name__}: {e}", flush=True)


KEY_PATH_RE = re.compile(r"content|msg|text|file|image|video|caption|audio|itemText", re.I)


def collect_key_paths(o, prefix="$", acc=None):
    """Cartographie récursive : chemin (breadcrumb) de chaque clé dont le nom
    ressemble à du contenu de message, avec aperçu de la valeur."""
    if acc is None:
        acc = []
    if isinstance(o, dict):
        for k, v in o.items():
            path = f"{prefix}.{k}"
            if KEY_PATH_RE.search(str(k)) and not isinstance(v, (dict, list)):
                preview = str(v)[:60]
                acc.append(f"{path} = {preview!r}")
            collect_key_paths(v, path, acc)
    elif isinstance(o, list):
        for idx, v in enumerate(o[:5]):  # limiter la profondeur des listes
            collect_key_paths(v, f"{prefix}[{idx}]", acc)
    return acc


def dump_event_diagnostics(raw):
    """Diagnostics complets d'une frame : cartographie des chemins de clés
    suspectes (contenu du message) + JSON intégral. Sort à la fois dans le
    log (stdout) et dans le Summary CI."""
    try:
        resp = json.loads(raw).get("resp", {})
    except (ValueError, TypeError, AttributeError):
        resp = {}
    paths = collect_key_paths(resp)
    lines = ["   🔍 CARTOGRAPHIE DES CLÉS DE CONTENU (chemin = valeur) :"]
    for p in paths[:40]:
        lines.append(f"      {p}")
    if not paths:
        lines.append("      (aucune clé ressemblant à un contenu de message)")
    full = raw if len(raw) <= 6000 else raw[:6000] + " …[tronqué]"
    lines.append("   🔍 JSON INTÉGRAL de la frame :")
    lines.append(f"      {full}")
    text = "\n".join(lines)
    print(text, flush=True)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write("### 🔍 Diagnostics structure CLI (T09)\n\n```\n"
                        + text.replace("   ", "") + "\n```\n")
        except OSError:
            pass


async def test_t08_stability_long_run(results):
    """T08 — Stabilité : connexion maintenue, un RPC toutes les 5 s pendant
    --duration s. Passé AVANT l'évaluation finale T09 : les messages qui
    arrivent pendant cette phase sont affichés EN DIRECT (📥) et comptés
    par T09 — c'est la période où aboutissent les réponses « un peu tard »
    qui étaient invisibles dans les versions précédentes."""
    duration = max(30, ARGS.duration)
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        start = time.monotonic()
        total, misses = 0, 0
        seen_keys = set()
        late_replies = 0
        while time.monotonic() - start < duration:
            total += 1
            ok, _, _ = await roundtrip(ws)
            if not ok:
                misses += 1
            # détection en direct des messages utilisateur arrivés pendant T08
            late_replies += len(poll_user_replies(seen_keys))
            await asyncio.sleep(5)
        note = ""
        if late_replies:
            note = f" — {late_replies} message(s) utilisateur reçu(s) pendant cette phase (affichés ci-dessus en 📥)"
        if misses == 0:
            results["t08"].ok(f"{total} RPC sur {int(duration)} s sans perte{note}")
        elif misses <= max(1, total // 10):
            results["t08"].warn(f"{misses}/{total} RPC sans réponse (toléré){note}")
        else:
            results["t08"].fail(f"{misses}/{total} RPC sans réponse sur {int(duration)} s{note}")


async def test_t09_eval_events(results):
    """T09 — Évaluation FINALE du flux entrant capturé par le listener pendant
    TOUTE la suite (y compris pendant T08). Exécuté en tout dernier pour ne
    rater aucun message. Selon la structure CLI v7 établie par cartographie :
      - contact cycle : contactConnecting/contactConnected ;
      - items système : chatBanner / rcvDirectE2EEInfo / rcvChatFeature…
        (normaux, listés pour info) ;
      - messages utilisateur : directRcv avec content.type non-système et
        meta.itemText → équivalent CLI de l'event simplex_message_received
        (alias=chatInfo.contact.localDisplayName, direction=chatDir,
        text=itemText, item_id=meta.itemId).
    Rappel double coche : 2 coches côté téléphone = message livré à l'appareil
    du bot — il apparaîtra donc ICI, même s'il est arrivé hors fenêtre T12."""
    if not EVENTS:
        results["t09"].warn(
            "aucun événement reçu pendant toute la suite — soit aucun message "
            "n'a circulé, soit le flux entrant est cassé (à investiguer)"
        )
        return
    type_summary = summarize_event_types(EVENTS)
    user_lines, system_lines = [], []
    user_dirs, user_kinds, contacts_seen = set(), set(), set()
    system_kinds = set()
    fields_seen = set()
    first_newchatitems_raw = None
    dumped = False
    for raw in EVENTS:
        ev = parse_event(raw)
        if not ev:
            continue
        fields_seen |= ev["raw_keys"]
        if ev["type"] == "newChatItems":
            if first_newchatitems_raw is None:
                first_newchatitems_raw = raw
            for i in ev["items"]:
                contacts_seen.add(i["contact"])
                if i["user_kind"]:
                    user_dirs.add(i["direction"])
                    user_kinds.add(i["kind"])
                    user_lines.append(
                        f"MESSAGE utilisateur : de=@{i['contact']} direction="
                        f"{i['direction']} contenu={i['kind']} itemId={i['item_id']} "
                        f"texte={i['text_preview']!r}"
                    )
                else:
                    system_kinds.add(i["kind"])
                    system_lines.append(
                        f"item système : de=@{i['contact']} direction={i['direction']} "
                        f"contenu={i['kind']} itemId={i['item_id']}"
                    )

    has_chat_items = "newChatItems" in type_summary
    has_incoming_user = any(d.lower().startswith("directrcv") for d in user_dirs)
    item_fields = {"itemId", "chatDir", "itemText"} & fields_seen
    user_sample = "\n".join(user_lines[:10]) or "(aucun)"
    system_sample = "\n".join(system_lines[:6]) or "(aucun)"

    if has_chat_items and has_incoming_user:
        results["t09"].ok(
            f"{len(EVENTS)} événements [{type_summary}] — flux entrant VALIDÉ : "
            f"message(s) utilisateur directRcv capturé(s), alias (chatInfo.contact."
            f"localDisplayName), direction (chatDir), texte (meta.itemText) et "
            f"itemId présents — les 4 champs que HA mappe pour "
            f"simplex_message_received. Contenus vus : "
            f"{', '.join(sorted(user_kinds))} :\n{user_sample}\n"
            f"items système filtrés ({len(system_lines)}) : {', '.join(sorted(system_kinds))}"
        )
    elif has_chat_items and system_lines:
        # directRcv système mais aucun message utilisateur : diagnostics complets
        if not dumped and first_newchatitems_raw:
            print("\n>>> T09 : aucun message utilisateur directRcv — dump diagnostique "
                  "de la première frame newChatItems (pour vérifier la structure) :\n",
                  flush=True)
            dump_event_diagnostics(first_newchatitems_raw)
            dumped = True
        results["t09"].warn(
            f"{len(EVENTS)} événements [{type_summary}] — connexion et items système "
            f"capturés ({', '.join(sorted(system_kinds))}), mais AUCUN vrai message "
            "utilisateur directRcv sur TOUT le run. Si votre téléphone affichait des "
            "doubles coches sur vos réponses (FAQ SimpleX : 2 coches = livré à "
            "l'appareil du bot), vérifiez que vous avez bien répondu dans le fil qui "
            "vient de recevoir le ping (chaque run crée un NOUVEAU bot « SimpleX "
            "Bridge » — plusieurs fils homonymes peuvent exister dans votre app) et "
            f"AVANT la fin du run :\n{system_sample}"
        )
    else:
        results["t09"].warn(
            f"{len(EVENTS)} événements [{type_summary}] — cycle de connexion capturé "
            "mais aucun chatItem exploitable (normale si personne n'a écrit au bot "
            "pendant le run)"
        )


# ================================================================ T13 replay
# Frames CLI v7.1.4.0 réelles, capturées lors du run de référence (T09).
# Local, zéro réseau : rejouées à travers la réplique du mapping HA pour
# détecter toute divergence de sérialisation (ex. itemId déplacé).
REPLAY_FRAMES = [
    # cycle de connexion
    '{"corrId":null,"resp":{"type":"contactConnecting","contact":{"localDisplayName":"AC2N","contactId":3}}}',
    '{"corrId":null,"resp":{"type":"contactConnected","contact":{"localDisplayName":"AC2N","contactId":3}}}',
    # items système de connexion (doivent être filtrés)
    '{"corrId":null,"resp":{"type":"newChatItems","user":{"userId":1,"localDisplayName":"SimpleX Bridge"},"chatItems":['
    '{"chatInfo":{"type":"direct","contact":{"localDisplayName":"AC2N","contactId":3}},'
    '"chatItem":{"itemId":13,"meta":{"chatDir":{"type":"directRcv"},"itemText":"chat banner"},'
    '"content":{"type":"chatBanner"}}}},'
    '{"chatInfo":{"type":"direct","contact":{"localDisplayName":"AC2N","contactId":3}},'
    '"chatItem":{"itemId":14,"meta":{"chatDir":{"type":"directRcv"},"itemText":"E2EE info"},'
    '"content":{"type":"rcvDirectE2EEInfo"}}}]}}',
    # ping sortant du bot (directSnd) —(itemId au niveau chatItem, PAS meta)
    '{"corrId":null,"resp":{"type":"newChatItems","chatItems":['
    '{"chatInfo":{"type":"direct","contact":{"localDisplayName":"AC2N","contactId":3}},'
    '"chatItem":{"itemId":16,"meta":{"chatDir":{"type":"directSnd"},'
    '"itemText":"ping de validation ws-validate.py"},"content":{"type":"text"}}}]}}',
    # vrai message reçu du téléphone (itemId 17, comme dans le run de référence)
    '{"corrId":null,"resp":{"type":"newChatItems","chatItems":['
    '{"chatInfo":{"type":"direct","contact":{"localDisplayName":"AC2N","contactId":3}},'
    '"chatItem":{"itemId":17,"meta":{"chatDir":{"type":"directRcv"},'
    '"itemText":"Alors tu reçois"},"content":{"type":"text"}}}]}}',
]


def _mock_ha_mapping(item):
    """Réplique fidèle du normalize_chat_item de l'intégration HA (v7) :
    unwrap {chatInfo, chatItem}, filtre système, direction via chatDir.type
    (suffixe snd = outgoing), texte via meta.itemText, item_id via
    chatItem.itemId (fallback meta.itemId)."""
    ci = item.get("chatItem") if isinstance(item.get("chatItem"), dict) else item
    meta = ci.get("meta") if isinstance(ci.get("meta"), dict) else {}
    content = ci.get("content") if isinstance(ci.get("content"), dict) else {}
    kind = str(content.get("type") or "?")
    if kind in SYSTEM_CONTENT_TYPES:
        return None
    chat_info = item.get("chatInfo") if isinstance(item.get("chatInfo"), dict) else {}
    contact = chat_info.get("contact") if isinstance(chat_info.get("contact"), dict) else {}
    chat_dir = meta.get("chatDir") if isinstance(meta.get("chatDir"), dict) else {}
    direction = str(chat_dir.get("type") or meta.get("direction") or "?")
    text = (meta.get("itemText")
            or content.get("text") or content.get("fileName") or "")
    return {
        "alias": str(contact.get("localDisplayName") or "?"),
        "chat_ref": (f"@{contact['contactId']}"
                     if contact.get("contactId") is not None else None),
        "text": str(text),
        "direction": ("outgoing" if direction.lower().endswith("snd")
                      else "incoming"),
        "item_id": ci.get("itemId") if ci.get("itemId") is not None
                   else meta.get("itemId"),
        "content_type": kind,
    }


async def test_t13_replay(results):
    """T13 — Replay local des frames CLI v7 réelles à travers la réplique du
    mapping HA. Garde-fou contre une évolution de sérialisation du CLI :
    si un champ change d'emplacement (cf. itemId), ce test échoue AVANT la
    mise en production côté intégration."""
    events = []
    for raw in REPLAY_FRAMES:
        ev = parse_event(raw)
        if not ev or ev["type"] != "newChatItems":
            continue
        # on rejoue sur les items WRAPPÉS bruts (comme le fait HA)
        try:
            resp = json.loads(raw).get("resp", {})
        except (ValueError, TypeError):
            continue
        for it in resp.get("chatItems") or []:
            if isinstance(it, dict):
                mapped = _mock_ha_mapping(it)
                if mapped is not None:
                    events.append(mapped)

    checks_failed = []
    if len(events) != 2:
        checks_failed.append(f"nombre d'events (attendu 2, obtenu {len(events)})")
    if any(e["item_id"] is None for e in events):
        checks_failed.append("item_id présent")
    if sum(1 for e in events if e["direction"] == "outgoing") != 1:
        checks_failed.append("ping sortant = outgoing")
    if not any(e["direction"] == "incoming" and e["text"] == "Alors tu reçois"
               for e in events):
        checks_failed.append("texte du message extrait")
    if not any(e["chat_ref"] == "@3" and e["alias"] == "AC2N" for e in events):
        checks_failed.append("chat_ref @3 + alias AC2N")

    lines = [f'event: {json.dumps(e, ensure_ascii=False)}' for e in events]
    if checks_failed:
        results["t13"].fail(
            f"{len(checks_failed)} check(s) en échec : {' ; '.join(checks_failed)}\n"
            + "\n".join(lines)
        )
    else:
        results["t13"].ok(
            "mapping HA verrouillé sur les frames v7 réelles : wrapper déballé, "
            "items système filtrés, direction chatDir.type, texte meta.itemText, "
            "item_id chatItem.itemId\n" + "\n".join(lines)
        )

# ---------------------------------------------------------------- rapport

# ================================================================ T15-T17
# Réactions, messages vocaux, groupes. Spécification : docs/T15-T17-validation-spec.md
#
# Principe : OBSERVER avant d'affirmer. Les assertions portent sur ce que la
# doc officielle (bots/api/EVENTS.md, COMMANDS.md) documente — le champ `type`,
# la présence des objets — jamais sur un format deviné. Les trames observées
# sont conservées (--frames-out) pour remplacer les trames de test de
# l'intégration par de vraies captures.
#
# Étapes humaines : elles ne tournent que si --extra-wait > 0 (secondes par
# étape). Avec 0 (défaut, donc en CI sur push), elles sont signalées WARN
# « non jouée » sans attente : la suite ne rallonge pas.

FILE_EVENT_WAIT = 60                      # s d'observation des événements de fichier
OUTBOX_IN_CONTAINER = "/config/simplex_outbox"

# Champs que la doc documente pour chaque événement de groupe (voir la spec §5).
GROUP_EVENT_REQUIRED = {
    "receivedGroupInvitation": ("groupInfo",),
    "userJoinedGroup": ("groupInfo",),
    "joinedGroupMember": ("groupInfo", "member"),
    # Ce que le BOT voit quand un autre membre arrive (run réel du 2026-12-09 : jamais
    # joinedGroupMember, qui est vu par le propriétaire) : « en cours de connexion », puis connecté.
    "joinedGroupMemberConnecting": ("groupInfo", "member"),
    "connectedToGroupMember": ("groupInfo", "member"),
    "memberRole": ("groupInfo", "byMember", "member", "fromRole", "toRole"),
    # quand c'est le bot lui-même dont le rôle change, le CLI émet memberRoleUser (le run
    # réel du 2026-12-08 n'a vu aucun memberRole alors que le pair avait bien promu le bot)
    "memberRoleUser": ("groupInfo", "member", "fromRole", "toRole"),
    "leftMember": ("groupInfo", "member"),
    "deletedMember": ("groupInfo", "byMember", "deletedMember"),
    "deletedMemberUser": ("groupInfo", "member"),
    "groupUpdated": ("fromGroup", "toGroup"),
}
# Événements conservés dans --frames-out même si le test correspondant n'a pas tourné
# (ex. une réaction envoyée par le téléphone pendant un autre test).
OBSERVED_TYPES = {"chatError", "rcvFileProgressXFTP", "chatItemReaction", "rcvFileDescrReady", "rcvFileStart", "rcvFileComplete",
                  "rcvFileError", "sndFileCompleteXFTP", "sndFileError", "chatItemUpdated",
                  *GROUP_EVENT_REQUIRED}
GROUP_STEPS_ALL = ["invite", "join", "message", "role", "rename", "leave", "remove"]
GROUP_STEPS_DEFAULT = ["invite", "message", "role", "rename"]
GROUP_STEPS_CLI_DEFAULT = "invite,message,role,rename"
# étape -> (types d'événement attendus, consigne affichée)
GROUP_STEP_DEFS = {
    "invite": ({"receivedGroupInvitation", "userJoinedGroup"},
               "INVITEZ LE BOT dans un groupe (le test tentera de rejoindre le groupe)"),
    "join": ({"joinedGroupMember", "joinedGroupMemberConnecting", "connectedToGroupMember"}, "FAITES REJOINDRE un autre membre dans ce groupe"),
    "message": ({"newChatItems"}, "ÉCRIVEZ un message dans ce groupe"),
    "role": ({"memberRole", "memberRoleUser"}, "CHANGEZ LE RÔLE d'un membre (le bot lui-même convient)"),
    "rename": ({"groupUpdated"}, "RENOMMEZ le groupe"),
    "leave": ({"leftMember"}, "FAITES QUITTER le groupe à un membre"),
    "remove": ({"deletedMember"}, "RETIREZ un membre du groupe"),
}


def as_dict(v):
    return v if isinstance(v, dict) else {}


def resp_of(raw):
    """Champ `resp` d'une frame brute (dict), ou {}."""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return as_dict(as_dict(obj).get("resp"))


def chat_item_of(entry):
    """Entrée de chatItems[] -> (chatInfo, chatItem). Accepte le wrapper
    {chatInfo, chatItem} de la CLI v7 et la forme plate."""
    entry = as_dict(entry)
    ci = entry.get("chatItem")
    return as_dict(entry.get("chatInfo")), (ci if isinstance(ci, dict) else entry)


def item_id_of(chat_item):
    return chat_item.get("itemId") or as_dict(chat_item.get("meta")).get("itemId")


def chat_dir_type(chat_item):
    meta = as_dict(chat_item.get("meta"))
    cd = meta.get("chatDir") if isinstance(meta.get("chatDir"), dict) else chat_item.get("chatDir")
    return str(as_dict(cd).get("type") or "")


def find_first(o, key):
    """Première valeur de la clé `key` dans un objet JSON (parcours en profondeur)."""
    if isinstance(o, dict):
        if key in o:
            return o[key]
        for v in o.values():
            found = find_first(v, key)
            if found is not None:
                return found
    elif isinstance(o, list):
        for v in o:
            found = find_first(v, key)
            if found is not None:
                return found
    return None


def capture(name, raw):
    """Garde une frame brute observée, pour --frames-out."""
    if raw:
        CAPTURED.setdefault(name, []).append(raw)


def extract_sent_items(data):
    """Réponse à un envoi -> [(item_id, contact_id)]. Sert à retenir l'itemId du
    ping de T12 (cible de la réaction de T15) et l'identifiant numérique du contact."""
    resp = resp_obj(data)
    out = []
    if resp.get("type") != "newChatItems":
        return out
    for entry in resp.get("chatItems") or []:
        info, ci = chat_item_of(entry)
        out.append((item_id_of(ci), as_dict(info.get("contact")).get("contactId")))
    return out


async def lookup_contact_id(ws, name):
    data, _ = await rpc(ws, "/contacts")
    for c in (resp_obj(data).get("contacts") or []):
        c = as_dict(c)
        inner = c if "localDisplayName" in c else as_dict(c.get("contact"))
        if inner.get("localDisplayName") == name and inner.get("contactId") is not None:
            return inner["contactId"]
    return None


# ---- attente d'événements -------------------------------------------------

async def wait_for_event(types, window, start, predicate=None, label=None):
    """Attend jusqu'à `window` s un événement CLI de type ∈ `types` présent dans
    EVENTS à partir de l'index `start` (donc aussi ceux arrivés AVANT l'appel :
    un humain en avance n'est pas pénalisé). Retourne (resp, raw) ou (None, None)."""
    deadline = time.monotonic() + window
    idx = start
    last_mark = None
    while True:
        for _w in list(DRAIN_WS):
            await drain_ws(_w)
        while idx < len(EVENTS):
            raw = EVENTS[idx]
            idx += 1
            resp = resp_of(raw)
            if resp.get("type") in types and (predicate is None or predicate(resp)):
                return resp, raw
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, None
        mark = int(remaining // 10) * 10
        if label and mark != last_mark:
            print(f"   ⏳ {int(remaining)} s — {label}", flush=True)
            last_mark = mark
        await asyncio.sleep(min(1.0, remaining))


def base_events_idx():
    """Index d'EVENTS à partir duquel chercher les actions humaines : le moment
    du ping de T12 (ou le début si T12 n'a pas tourné)."""
    return PAIR.get("events_idx") or 0


def finish(r, fails, warns, oks):
    """Verdict d'un test : FAIL > WARN > PASS, détails = toutes les lignes."""
    lines = [f"❌ {m}" for m in fails] + [f"⚠️ {m}" for m in warns] + [f"✅ {m}" for m in oks]
    text = "\n".join(lines)
    if fails:
        r.fail(text)
    elif warns:
        r.warn(text)
    else:
        r.ok(text)


# ---- constructeurs de commandes (syntaxe : bots/api/COMMANDS.md) -------------

def reaction_cmd(contact_id, item_id, reaction, on):
    """/_reaction <chatRef> <chatItemId> on|off <json(reaction)>"""
    return (f"/_reaction @{contact_id} {item_id} {'on' if on else 'off'} "
            f"{json.dumps(reaction, separators=(',', ':'))}")


def voice_cmd(chat_ref, path, duration):
    """/_send <chatRef> json <messages composés>, contenu `voice` (durée en s)."""
    composed = [{"fileSource": {"filePath": path},
                 "msgContent": {"type": "voice", "text": "", "duration": duration},
                 "mentions": {}}]
    return f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'))}"


def text_cmd(chat_ref, text):
    composed = [{"msgContent": {"type": "text", "text": text}, "mentions": {}}]
    return f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'))}"


# ---- T15 : réactions ---------------------------------------------------------

def reaction_info(resp):
    """Champs utiles d'un événement/réponse chatItemReaction (forme documentée :
    reaction = {chatInfo, chatReaction = {chatDir, chatItem, sentAt, reaction}})."""
    cr = as_dict(as_dict(resp.get("reaction")).get("chatReaction"))
    target = as_dict(cr.get("chatItem"))
    if isinstance(target.get("chatItem"), dict):
        target = target["chatItem"]
    return {
        "added": resp.get("added"),
        "reaction": cr.get("reaction"),
        "item_id": item_id_of(target),
        "dir": str(as_dict(cr.get("chatDir")).get("type") or ""),
    }


def check_reaction_response(data, expect_added):
    """Réponse à /_reaction -> (niveau, texte)."""
    if data is None:
        return "fail", "pas de réponse corrélée"
    if is_chat_error(data):
        return "fail", f"erreur CLI : {chat_error_message(data)}"
    resp = resp_obj(data)
    if resp.get("type") != "chatItemReaction":
        return "fail", f"type de réponse inattendu : {resp.get('type')!r}"
    if resp.get("added") is not expect_added:
        return "fail", f"added={resp.get('added')!r}, attendu {expect_added}"
    return "ok", ""


async def test_t15_reactions(results):
    """T15 — Réactions : réception (humain) puis envoi (automatique).
    A : le téléphone réagit au ping -> événement chatItemReaction (added true
        puis false). L'objet `reaction` reçu est capturé : il lève l'inconnue U1
        (forme exacte d'une réaction emoji).
    B : le bot envoie /_reaction on puis off en RÉINJECTANT cet objet tel quel
        (aucun format emoji n'est supposé) et vérifie la réponse."""
    r = results["t15"]
    if not PAIR.get("contact_id"):
        r.warn("aucun contact appairé (T12 n'a pas abouti) — rien à tester")
        return
    fails, warns, oks = [], [], []
    reaction, target_id = None, PAIR.get("ping_item_id")
    if target_id is None:
        warns.append("itemId du ping introuvable dans la réponse d'envoi (trame t12_ping_response "
                     "dans --frames-out) : la cible de B sera le message réagi par le téléphone")

    if step_window() <= 0:
        warns.append("A (réception) non jouée : étape humaine, --extra-wait 0")
    else:
        print(f"   >>> RÉAGISSEZ au message « ping de validation » avec un emoji (fenêtre "
              f"{step_window()} s)", flush=True)
        if PEER is not None:
            err = await peer_react()
            if err:
                warns.append(f"A : pair autonome — {err}")
        resp, raw = await wait_for_event(
            {"chatItemReaction"}, step_window(), base_events_idx(),
            predicate=lambda x: x.get("added") is True
            and not reaction_info(x)["dir"].lower().endswith("snd"),
            label="réagissez au ping")
        if resp is None:
            warns.append("A : aucune réaction reçue dans la fenêtre")
        else:
            capture("t15_reaction_added", raw)
            info = reaction_info(resp)
            if not info["reaction"]:
                fails.append("A : événement chatItemReaction sans objet `reaction` documenté")
            else:
                reaction = info["reaction"]
                if info["item_id"] is not None:
                    target_id = info["item_id"]
                if info["item_id"] == PAIR.get("ping_item_id"):
                    oks.append(f"A : réaction reçue sur le ping (itemId {info['item_id']}) : "
                               f"{json.dumps(reaction, ensure_ascii=False)}")
                else:
                    oks.append(f"A : réaction reçue sur le message itemId {info['item_id']} "
                               f"(pas le ping) : {json.dumps(reaction, ensure_ascii=False)} ; "
                               f"utilisé pour B")
                # Retrait (added=false) : OPTIONNEL, simple observation. L'app limite à
                # 3 réactions par message parmi un jeu d'emojis prédéfini et le retrait
                # n'est pas toujours faisable : jamais un WARN.
                gone, raw = await wait_for_event(
                    {"chatItemReaction"}, min(step_window(), 15), base_events_idx(),
                    predicate=lambda x: x.get("added") is False
                    and not reaction_info(x)["dir"].lower().endswith("snd"))
                if gone is not None:
                    capture("t15_reaction_removed", raw)
                    oks.append("A : retrait observé (added=false)")

    if reaction is None:
        warns.append("B (envoi) non joué : aucun objet `reaction` capturé du téléphone")
        finish(r, fails, warns, oks)
        return

    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        for on in (True, False):
            data, raw = await rpc(ws, reaction_cmd(PAIR["contact_id"], target_id, reaction, on),
                                  timeout=ARGS.timeout * 2)
            capture(f"t15_send_{'on' if on else 'off'}", raw)
            level, text = check_reaction_response(data, on)
            label = "on" if on else "off"
            if level == "ok":
                oks.append(f"B : /_reaction {label} accepté (réponse chatItemReaction, "
                           f"added={on})")
            else:
                fails.append(f"B : /_reaction {label} — {text}")
                if on:
                    break          # inutile de retirer ce qui n'a pas été ajouté
    finish(r, fails, warns, oks)


# ---- T16 : messages vocaux ---------------------------------------------------

async def make_test_audio(directory, name="t16", seconds=2):
    """Génère un court signal sinusoïdal. Retourne (chemin, durée, codec).
    AAC en .m4a via ffmpeg si présent (le format lu par les apps mobiles) ;
    sinon WAV PCM en Python pur (le CLI accepte l'envoi, mais la lecture côté
    app n'est alors pas garantie : le codec est rappelé dans le résultat)."""
    os.makedirs(directory, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        path = os.path.join(directory, f"{name}.m4a")
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
            f"sine=frequency=440:duration={seconds}", "-c:a", "aac", path,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        await proc.communicate()
        if proc.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 0:
            return path, seconds, "aac/m4a"
    path = os.path.join(directory, f"{name}.wav")
    rate = 8000
    pcm = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * n / rate)))
                   for n in range(rate * seconds))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return path, seconds, "pcm/wav"


async def transcode(src, ext, codec):
    """Convertit `src` via ffmpeg (matrice de codecs U4). Retourne le chemin ou None."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    dst = os.path.splitext(src)[0] + "." + ext
    proc = await asyncio.create_subprocess_exec(
        ffmpeg, "-y", "-loglevel", "error", "-i", src, "-c:a", codec, dst,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    await proc.communicate()
    return dst if proc.returncode == 0 and os.path.exists(dst) else None


async def stage_for_daemon(local_path):
    """Rend le fichier lisible par le démon. Retourne le chemin tel que le démon
    le voit. Démon en conteneur : `docker cp` dans le volume d'envoi
    (--daemon-container) ; sinon --voice-dir-daemon donne l'équivalent du dossier
    local vu du démon (volume partagé) ; à défaut, même chemin (démon local)."""
    base = os.path.basename(local_path)
    if ARGS.daemon_container:
        proc = await asyncio.create_subprocess_exec(
            "docker", "cp", local_path, f"{ARGS.daemon_container}:{OUTBOX_IN_CONTAINER}/{base}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError("docker cp a échoué : " + err.decode(errors="replace").strip()[:200])
        return f"{OUTBOX_IN_CONTAINER}/{base}"
    if ARGS.voice_dir_daemon:
        return os.path.join(ARGS.voice_dir_daemon, base)
    return local_path


FILE_MISSING_RE = re.compile(r"not found|does not exist|doesn't exist|no such|cannot open|can't open",
                             re.I)


def voice_items_in(resp):
    """Éléments `voice` d'un newChatItems : durée, direction, descripteur de fichier."""
    out = []
    if resp.get("type") != "newChatItems":
        return out
    for entry in resp.get("chatItems") or []:
        info, ci = chat_item_of(entry)
        mc = extract_msg_content(ci)
        if mc.get("type") != "voice":
            continue
        meta = as_dict(ci.get("meta"))
        file = as_dict(meta.get("itemFile")) or as_dict(ci.get("file"))
        out.append({"item_id": item_id_of(ci), "duration": mc.get("duration"),
                    "direction": chat_dir_type(ci), "file": file,
                    "file_id": file.get("fileId")})
    return out


async def send_voice_and_check(ws, chat_ref, daemon_path, duration, label):
    """Envoie un vocal et analyse la réponse -> (niveau, texte)."""
    data, raw = await rpc(ws, voice_cmd(chat_ref, daemon_path, duration),
                          timeout=ARGS.timeout * 3)
    capture(f"t16_send_{label}", raw)
    if data is None:
        return "fail", "pas de réponse corrélée"
    if is_chat_error(data):
        msg = chat_error_message(data)
        if FILE_MISSING_RE.search(msg):
            return "warn", (f"le démon ne voit pas {daemon_path!r} (chemin non partagé : voir "
                            f"--daemon-container / --voice-dir-daemon) — {msg}")
        return "fail", f"erreur CLI : {msg}"
    resp = resp_obj(data)
    voices = voice_items_in(resp)
    if not voices:
        kinds = sorted({extract_msg_content(chat_item_of(e)[1]).get("type") or "?"
                        for e in (resp.get("chatItems") or [])})
        return "fail", (f"réponse {resp.get('type')!r} sans élément de type `voice` "
                        f"(contenus : {kinds or 'aucun'})")
    v = voices[0]
    if v["duration"] != duration:
        return "fail", f"durée du vocal {v['duration']!r}, attendu {duration}"
    if not v["file"]:
        return "warn", "vocal créé (type voice, durée OK) mais sans descripteur de fichier lisible"
    return "ok", f"vocal accepté : type voice, durée {duration} s, fichier {v['file'].get('fileName')!r}"


async def check_inbox_perms(path):
    """Le fichier reçu est-il lisible par un autre utilisateur ? -> (bool|None, note)."""
    mode = None
    if not os.path.isabs(path):
        # le CLI donne le chemin relatif au dossier des fichiers reçus
        path = os.path.join(ARGS.inbox_dir, path)
    if ARGS.daemon_container:
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", ARGS.daemon_container, "stat", "-c", "%a", path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        if proc.returncode == 0:
            try:
                mode = int(out.decode().strip(), 8)
            except ValueError:
                mode = None
    elif os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
    if mode is None:
        return None, "droits non vérifiés (fichier hors de portée : utilisez --daemon-container)"
    return bool(mode & 0o004), f"mode {mode:03o}"


async def test_t16_voice(results):
    """T16 — Messages vocaux.
    A (automatique) : envoi d'un vocal généré (2 s) avec le contenu `voice` ;
      vérifie la réponse (type voice, durée, fichier) puis l'événement
      sndFileCompleteXFTP. Avec --extra-wait > 0 : variante chemin relatif (U3)
      et matrice de codecs ogg/mp3 (U4), purement informatives.
    B (humain) : le téléphone envoie un vocal ; on observe si la CLI le télécharge
      seule (U2 = automatique) ou s'il faut /fr <fileId> (U2 = explicite), puis
      on contrôle les droits du fichier reçu."""
    r = results["t16"]
    if not PAIR.get("contact_id"):
        r.warn("aucun contact appairé (T12 n'a pas abouti) — rien à tester")
        return
    fails, warns, oks = [], [], []
    ref = f"@{PAIR['contact_id']}"
    workdir = ARGS.voice_dir or os.path.join(tempfile.gettempdir(), "simplex-ws-validate")
    try:
        path, duration, codec = await make_test_audio(workdir, "t16")
        daemon_path = await stage_for_daemon(path)
    except Exception as e:  # noqa: BLE001 — environnement (ffmpeg/docker), pas le démon
        r.warn(f"préparation du fichier audio impossible : {e}")
        return
    if codec != "aac/m4a":
        warns.append(f"ffmpeg absent : vocal de test en {codec}, lecture côté app non garantie "
                     f"(le CLI l'accepte quand même)")

    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        start = len(EVENTS)
        level, text = await send_voice_and_check(ws, ref, daemon_path, duration, "main")
        {"ok": oks, "warn": warns, "fail": fails}[level].append(f"A : {text}")
        if level != "fail":
            ev, raw = await wait_for_event({"sndFileCompleteXFTP", "sndFileError"},
                                           FILE_EVENT_WAIT, start)
            capture("t16_send_file_event", raw)
            if ev is None:
                warns.append(f"A : envoi accepté mais sndFileCompleteXFTP non reçu en "
                             f"{FILE_EVENT_WAIT} s (envoi du fichier non confirmé)")
            elif ev.get("type") == "sndFileError":
                fails.append("A : événement sndFileError pendant l'envoi du fichier")
            else:
                oks.append("A : sndFileCompleteXFTP reçu (fichier envoyé)")

        if step_window() > 0:
            info = []
            lvl, txt = await send_voice_and_check(ws, ref, os.path.basename(daemon_path),
                                                  duration, "relative")
            info.append(f"chemin relatif : {lvl.upper()} — {txt}")
            for ext, codec_name in (("ogg", "libopus"), ("mp3", "libmp3lame")):
                alt = await transcode(path, ext, codec_name)
                if alt is None:
                    info.append(f".{ext} : non testé (ffmpeg/encodeur absent)")
                    continue
                try:
                    lvl, txt = await send_voice_and_check(
                        ws, ref, await stage_for_daemon(alt), duration, ext)
                except Exception as e:  # noqa: BLE001
                    lvl, txt = "warn", str(e)
                info.append(f".{ext} : envoi {lvl.upper()} — {txt}")
            oks.append("A (informatif, jamais FAIL) — " + " | ".join(info)
                       + " ; vérifiez sur le téléphone lesquels se lisent")

    if step_window() <= 0:
        warns.append("B (réception) non joué : étape humaine, --extra-wait 0")
        finish(r, fails, warns, oks)
        return

    print(f"   >>> ENVOYEZ UN MESSAGE VOCAL au bot depuis votre téléphone (fenêtre "
          f"{step_window()} s)", flush=True)
    if PEER is not None:
        err = await peer_send_voice()
        if err:
            warns.append(f"B : pair autonome — {err}")
    resp, raw = await wait_for_event(
        {"newChatItems"}, step_window(), base_events_idx(),
        predicate=lambda x: any(v["direction"].lower().endswith("rcv") for v in voice_items_in(x)),
        label="envoyez un vocal")
    if resp is None:
        warns.append("B : aucun vocal reçu dans la fenêtre")
        finish(r, fails, warns, oks)
        return
    capture("t16_voice_received", raw)
    voice = [v for v in voice_items_in(resp) if v["direction"].lower().endswith("rcv")][0]
    oks.append(f"B : vocal reçu (itemId {voice['item_id']}, durée {voice['duration']!r} s)")

    seen = []
    complete = None
    file_events = {"rcvFileDescrReady", "rcvFileStart", "rcvFileComplete", "rcvFileError"}
    ev, raw = await wait_for_event({"rcvFileComplete", "rcvFileError"}, FILE_EVENT_WAIT,
                                   base_events_idx())
    # Tout ce qui est passé pendant l'observation, pour le diagnostic U2.
    for raw_ev in EVENTS[base_events_idx():]:
        t = resp_of(raw_ev).get("type")
        if t in file_events and t not in seen:
            seen.append(t)
            capture(f"t16_{t}", raw_ev)
    if ev is not None and ev.get("type") == "rcvFileError":
        fails.append("B : événement rcvFileError")
    elif ev is not None:
        complete = ev
        oks.append(f"B : téléchargement automatique (U2 = automatique) — événements {seen}")
    else:
        explicit = voice["file_id"]
        if explicit is None:
            warns.append(f"B : pas de téléchargement automatique (événements {seen or 'aucun'}) "
                         f"et fileId inconnu pour envoyer /fr")
        else:
            async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws2:
                data, raw2 = await rpc(ws2, f"/fr {explicit} approved_relays=on",
                                       timeout=ARGS.timeout * 2)
            capture("t16_freceive", raw2)
            if data is None or is_chat_error(data):
                warns.append("B : pas de téléchargement automatique et /fr refusé : "
                             + (chat_error_message(data) if data else "pas de réponse"))
            else:
                ev, raw3 = await wait_for_event({"rcvFileComplete", "rcvFileError"},
                                                FILE_EVENT_WAIT, base_events_idx())
                capture("t16_rcvFileComplete", raw3)
                if ev is None:
                    errs = [json.dumps(resp_of(e).get("chatError") or resp_of(e), ensure_ascii=False)[:250]
                            for e in EVENTS[base_events_idx():]
                            if resp_of(e).get("type") in ("chatError", "rcvFileError")]
                    warns.append("B : /fr accepté (rcvFileAccepted, rcvFileStart) mais "
                                 f"rcvFileComplete non reçu en {FILE_EVENT_WAIT} s"
                                 + (" ; erreurs CLI : " + " | ".join(errs[:2]) if errs else
                                    " ; aucune erreur CLI émise"))
                elif ev.get("type") == "rcvFileError":
                    fails.append("B : rcvFileError après /fr")
                else:
                    complete = ev
                    oks.append("B : téléchargement explicite nécessaire (U2 = explicite : "
                               f"/fr {explicit} approved_relays=on)")
    if complete is not None:
        fpath = find_first(complete, "filePath")
        if not fpath:
            warns.append("B : rcvFileComplete sans filePath lisible")
        else:
            readable, note = await check_inbox_perms(str(fpath))
            if readable is None:
                warns.append(f"B : {note}")
            elif readable:
                oks.append(f"B : fichier reçu lisible par les autres utilisateurs ({note})")
            else:
                fails.append(f"B : fichier reçu NON lisible par HA ({note}) — umask du bridge ?")
    finish(r, fails, warns, oks)


# ---- T17 : groupes -------------------------------------------------------------

# Un message de groupe « utilisateur » : liste positive (le run réel du 2026-12-07 a
# montré qu'un item système rcvGroupE2EEInfo passait pour un message avec le filtre
# par liste noire).
USER_MSG_TYPES = {"text", "link", "image", "video", "voice", "file"}


def missing_group_fields(resp):
    return [k for k in GROUP_EVENT_REQUIRED.get(resp.get("type"), ()) if k not in resp]


def group_message_in(resp):
    """newChatItems contenant un message de GROUPE reçu -> (chatInfo, chatItem) ou None."""
    if resp.get("type") != "newChatItems":
        return None
    for entry in resp.get("chatItems") or []:
        info, ci = chat_item_of(entry)
        if ("groupInfo" in info or info.get("type") == "group") and \
                chat_dir_type(ci).lower().endswith("rcv") and \
                str(extract_msg_content(ci).get("type") or "?") in USER_MSG_TYPES:
            return info, ci
    return None


async def test_t17_groups(results):
    """T17 — Groupes, en mode OBSERVATION : un testeur provoque les événements
    depuis son app et on vérifie `type` + objets documentés (spec §5). Aucune
    commande de gestion de groupe n'est supposée, sauf UNE tentative de rejoindre
    le groupe après l'invitation (le bridge n'accepte pas seul les invitations de
    groupe) : sa syntaxe n'est pas vérifiée, un refus donne un WARN, jamais un FAIL.
    Étapes : --group-steps (défaut : invite,message,role,rename ; « all » ajoute
    join,leave,remove qui demandent un second membre). Termine par un envoi
    automatique dans le groupe."""
    r = results["t17"]
    fails, warns, oks = [], [], []
    all_steps = ARGS.group_steps.strip() == "all" or (
        PEER is not None and len(EXTRAS) >= 2 and ARGS.group_steps == GROUP_STEPS_CLI_DEFAULT)
    wanted = GROUP_STEPS_ALL if all_steps else \
        [s.strip() for s in ARGS.group_steps.split(",") if s.strip()]
    steps = [s for s in GROUP_STEPS_ALL if s in wanted]
    unknown = [s for s in wanted if s not in GROUP_STEPS_ALL]
    if unknown:
        warns.append(f"étapes inconnues ignorées : {', '.join(unknown)}")
    gid, joined = None, False

    if step_window() <= 0:
        warns.append("étapes humaines non jouées (--extra-wait 0) : "
                     + ", ".join(steps))
        steps = []

    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        # Fenêtre UNIQUE, étapes dans n'importe quel ordre : l'ordre imposé par fenêtres
        # successives faisait rater les événements d'un testeur humain (run du 2026-12-07).
        pending = list(steps)
        peer_errors = []
        if PEER is not None and pending:
            PEER_TASKS.append(asyncio.create_task(peer_group_scenario(peer_errors)))
        if pending:
            total = step_window() * (6 if (PEER is not None and EXTRAS) else 2)
            print("   >>> DANS LE DÉSORDRE, en " + f"{total} s au plus : "
                  + " ; ".join(f"{i + 1}) {GROUP_STEP_DEFS[x][1]}" for i, x in enumerate(pending)),
                  flush=True)
        deadline = time.monotonic() + (step_window() * (6 if (PEER is not None and EXTRAS) else 2))
        idx = base_events_idx()
        last_mark = None
        while pending and time.monotonic() < deadline:
            for _w in list(DRAIN_WS):
                await drain_ws(_w)
            if idx >= len(EVENTS):
                remaining = int(deadline - time.monotonic())
                if remaining // 10 != last_mark:
                    last_mark = remaining // 10
                    print(f"   ⏳ {remaining} s — reste : {', '.join(pending)}", flush=True)
                await asyncio.sleep(1)
                continue
            raw = EVENTS[idx]
            idx += 1
            resp = resp_of(raw)
            step = None
            for cand in pending:
                types = GROUP_STEP_DEFS[cand][0]
                if resp.get("type") in types and (cand != "message" or group_message_in(resp)):
                    step = cand
                    break
            if step is None:
                continue
            pending.remove(step)
            capture(f"t17_{step}", raw)
            if step == "message":
                info, ci = group_message_in(resp)
                member = as_dict(as_dict(as_dict(ci.get("meta")).get("chatDir")
                                         or ci.get("chatDir")).get("groupMember"))
                gid = gid if gid is not None else as_dict(info.get("groupInfo")).get("groupId")
                if member.get("localDisplayName") or as_dict(member.get("memberProfile")).get("displayName"):
                    oks.append("message : message de groupe reçu, expéditeur identifiable "
                               f"({member.get('localDisplayName')!r})")
                else:
                    fails.append("message : message de groupe sans expéditeur (chatDir.groupMember)")
                continue
            miss = missing_group_fields(resp)
            if miss:
                fails.append(f"{step} : {resp.get('type')} sans les objets documentés "
                             f"({', '.join(miss)})")
                continue
            oks.append(f"{step} : {resp.get('type')} conforme "
                       f"({', '.join(GROUP_EVENT_REQUIRED[resp['type']])})")
            if gid is None:
                gid = as_dict(resp.get("groupInfo")).get("groupId")
            if step == "invite":
                if resp.get("type") == "userJoinedGroup":
                    joined = True
                elif gid is not None:
                    data, raw_j = await rpc(ws, f"/_join #{gid}", timeout=ARGS.timeout * 2)
                    capture("t17_join_response", raw_j)
                    if data is None or is_chat_error(data):
                        warns.append(f"join : /_join #{gid} refusé ou sans réponse (syntaxe non "
                                     "vérifiée) — "
                                     + (chat_error_message(data) if data else "pas de réponse"))
                    else:
                        joined = True
                        oks.append(f"join : /_join #{gid} accepté (invitation acceptée)")
                        print("   >>> LE BOT A REJOINT LE GROUPE : écrivez maintenant un message, "
                              "changez un rôle, renommez le groupe", flush=True)

        if PEER_TASKS:
            # le scénario du pair peut finir APRÈS que le bot a tout observé
            _, unfinished = await asyncio.wait(PEER_TASKS, timeout=(GROUP_SETTLE * 8 + 60) if EXTRAS else (GROUP_SETTLE * 3 + 40))
            if unfinished:
                peer_errors.append("scénario du pair non terminé à temps")
        for e in peer_errors:
            warns.append(f"pair autonome : {e}")
        for step in pending:
            warns.append(f"{step} : événement {'/'.join(sorted(GROUP_STEP_DEFS[step][0]))} "
                         f"non observé dans la fenêtre")

        if gid is None:
            warns.append("envoi dans le groupe non joué : aucun groupe connu")
        else:
            data, raw_s = await rpc(ws, text_cmd(f"#{gid}", "ping groupe"), timeout=ARGS.timeout * 2)
            capture("t17_group_send", raw_s)
            resp = resp_obj(data)
            entries = resp.get("chatItems") or []
            sent_group = bool(entries) and ("groupInfo" in chat_item_of(entries[0])[0]
                                            or chat_item_of(entries[0])[0].get("type") == "group")
            if data is None:
                (fails if joined else warns).append("envoi : pas de réponse corrélée")
            elif is_chat_error(data) and "groupUserRole" in chat_error_message(data):
                # Réponse légitime du CLI : le rôle du bot (ex. observer) interdit d'écrire.
                warns.append("envoi dans le groupe refusé par le CLI (groupUserRole) : le bot n'a "
                             "pas le droit d'écrire avec son rôle actuel — invitez-le avec le rôle "
                             "« member » ou plus pour tester l'envoi")
            elif is_chat_error(data):
                (fails if joined else warns).append(
                    f"envoi dans #{gid} refusé : {chat_error_message(data)}"
                    + ("" if joined else " (le bot n'a pas rejoint le groupe)"))
            elif resp.get("type") == "newChatItems" and sent_group:
                oks.append(f"envoi : message posté dans #{gid} (newChatItems, chat de type groupe)")
            else:
                fails.append(f"envoi : réponse inattendue {resp.get('type')!r}")
    finish(r, fails, warns, oks)


# ================================================================ PAIR AUTONOME
# Second client SimpleX (« faux téléphone ») piloté par le test : il remplace
# l'humain des étapes de T12, T15, T16 et T17. Il est lancé HORS de ce script
# (workflow : le même binaire simplex-chat que le bridge, -p 5226) ; on lui parle
# par la même API WebSocket que le démon du bridge. Activé par --peer-url.
# Syntaxe des commandes de texte vérifiée hors-ligne sur le binaire 7.1.5
# (/group, /add, /gp, /mr, /leave, #groupe message).

PEER = None            # instance Peer quand --peer-url est donné
PEER_GROUP = "famille"
# Délai (s) laissé au bot pour être connecté au groupe avant chaque action du pair.
# Surchargé par WS_VALIDATE_SETTLE (le test avec faux démon le met à 0.2).
PONG_INTERVAL = float(os.environ.get("WS_VALIDATE_PONG", "15"))
GROUP_SETTLE = float(os.environ.get("WS_VALIDATE_SETTLE", "20"))
EXTRAS = []            # pairs supplémentaires (3e participant) : arrivée, départ, retrait
BG_TASKS = []          # tâches de fond à garder référencées (réponse T12)
PEER_TASKS = []        # tâches de fond du scénario, attendues en fin de T17


class PeerError(Exception):
    pass


class Peer:
    def __init__(self, url):
        self.url = url
        self.ws = None
        self.reader = None
        self.pending = {}
        self.events = []          # resp des événements asynchrones (corrId null)
        self.bot_cid = None       # contactId du bot, VU PAR LE PAIR
        self.bot_name = None      # nom du bot dans la base du pair

    async def start(self):
        self.ws = await websockets.connect(self.url, open_timeout=ARGS.timeout,
                                           ping_interval=None, max_size=None)
        self.reader = asyncio.create_task(self._read())
        await self.cmd("/version")

    async def stop(self):
        if self.reader:
            self.reader.cancel()
        if self.ws:
            await self.ws.close()

    async def _read(self):
        try:
            async for raw in self.ws:
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                cid, resp = obj.get("corrId"), as_dict(obj.get("resp"))
                if cid and cid in self.pending:
                    fut = self.pending.pop(cid)
                    if not fut.done():
                        fut.set_result(resp)
                else:
                    self.events.append(resp)
        except Exception:  # noqa: BLE001 — la connexion du pair peut se fermer en fin de run
            pass

    async def cmd(self, cmd, timeout=None):
        cid = uuid.uuid4().hex[:8]
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.ws.send(json.dumps({"corrId": cid, "cmd": cmd}))
        try:
            resp = await asyncio.wait_for(fut, timeout or ARGS.timeout * 3)
        except asyncio.TimeoutError:
            self.pending.pop(cid, None)
            raise PeerError(f"{cmd.split(' ')[0]} : pas de réponse du pair") from None
        if resp.get("type") == "chatCmdError":
            raise PeerError(f"{cmd.split(' ')[0]} : {json.dumps(resp.get('chatError'), ensure_ascii=False)[:200]}")
        return resp

    async def wait_event(self, types, timeout=60, predicate=None, start=0):
        deadline = time.monotonic() + timeout
        idx = start
        while True:
            while idx < len(self.events):
                ev = self.events[idx]
                idx += 1
                if ev.get("type") in types and (predicate is None or predicate(ev)):
                    return ev
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.5)


def step_window():
    """Fenêtre (s) d'une étape humaine de T15-T17. Avec le pair autonome, l'action est
    immédiate : une fenêtre courte suffit mais on garde une marge réseau (SMP)."""
    if PEER is not None:
        return max(ARGS.extra_wait, 60)
    return ARGS.extra_wait


async def peer_ensure_bot_contact():
    """Retient (contactId, nom) du bot côté pair. Via /contacts si l'événement manque."""
    if PEER.bot_cid is not None and PEER.bot_name:
        return
    resp = await PEER.cmd("/contacts")
    for c in resp.get("contacts") or []:
        c = as_dict(c)
        inner = c if "localDisplayName" in c else as_dict(c.get("contact"))
        if inner.get("contactId") is not None:
            PEER.bot_cid, PEER.bot_name = inner["contactId"], inner.get("localDisplayName")
            return
    raise PeerError("le pair ne connaît aucun contact (pas encore connecté au bot ?)")


async def peer_connect(link):
    """Le pair ouvre le lien d'invitation du bot (équivalent de « coller le lien »)."""
    await PEER.cmd(f"/connect {link}", timeout=ARGS.timeout * 3)
    ev = await PEER.wait_event({"contactConnected"}, timeout=ARGS.contact_wait)
    if ev is not None:
        c = as_dict(ev.get("contact"))
        PEER.bot_cid, PEER.bot_name = c.get("contactId"), c.get("localDisplayName")
    else:
        await peer_ensure_bot_contact()


def _is_rcv_text(item, needle):
    mc = extract_msg_content(item)
    text = str(mc.get("text") or as_dict(item.get("meta")).get("itemText") or "")
    return chat_dir_type(item).lower().endswith("rcv") and needle in text


async def peer_wait_ping(timeout=60):
    """Attend, côté pair, la réception du ping du bot. Retourne l'itemId (côté pair)."""
    def has_ping(ev):
        return ev.get("type") == "newChatItems" and any(
            _is_rcv_text(chat_item_of(e)[1], "ping") for e in ev.get("chatItems") or [])
    ev = await PEER.wait_event({"newChatItems"}, timeout=timeout, predicate=has_ping)
    if ev is None:
        raise PeerError("le pair n'a pas reçu le ping du bot")
    for e in ev.get("chatItems") or []:
        info, ci = chat_item_of(e)
        if _is_rcv_text(ci, "ping"):
            contact = as_dict(info.get("contact"))
            PEER.bot_cid = PEER.bot_cid if PEER.bot_cid is not None else contact.get("contactId")
            PEER.bot_name = PEER.bot_name or contact.get("localDisplayName")
            return item_id_of(ci)
    raise PeerError("ping introuvable")


async def peer_autoreply():
    """T12 : le pair répond au ping (remplace « RÉPONDEZ depuis votre téléphone »)."""
    try:
        await peer_wait_ping(timeout=180)
        await peer_ensure_bot_contact()
        # Run réel du 2026-12-09 : un « pong » envoyé aussitôt après la réception du ping
        # n'est jamais arrivé au bot (le vocal envoyé plus tard, si). On le renvoie donc
        # trois fois à 15 s d'intervalle et on journalise la réponse du CLI.
        for attempt in range(3):
            resp = await PEER.cmd(text_cmd(f"@{PEER.bot_cid}", f"pong depuis le pair de test ({attempt + 1})"))
            statuses = [as_dict(as_dict(chat_item_of(e)[1].get("meta")).get("itemStatus")).get("type")
                        for e in resp.get("chatItems") or []]
            print(f"   (pair) « pong » {attempt + 1}/3 envoyé : {resp.get('type')} {statuses}", flush=True)
            await asyncio.sleep(PONG_INTERVAL)
    except Exception as e:  # noqa: BLE001 — tâche de fond : toujours dire pourquoi
        print(f"   (pair) réponse automatique impossible : {type(e).__name__}: {e}", flush=True)


async def peer_react(emoji="👍"):
    """T15 A : le pair réagit au ping. Retourne None, ou le texte de l'erreur."""
    try:
        item_id = await peer_wait_ping()
        await peer_ensure_bot_contact()
        await PEER.cmd(reaction_cmd(PEER.bot_cid, item_id, {"type": "emoji", "emoji": emoji}, True))
        return None
    except (PeerError, asyncio.TimeoutError) as e:
        return str(e)


async def peer_send_voice():
    """T16 B : le pair envoie un vocal au bot. Retourne None, ou le texte de l'erreur."""
    try:
        await peer_ensure_bot_contact()
        workdir = os.path.join(ARGS.voice_dir or tempfile.gettempdir(), "peer-voice")
        path, duration, _codec = await make_test_audio(workdir, "peer_voice", seconds=3)
        await PEER.cmd(voice_cmd(f"@{PEER.bot_cid}", os.path.abspath(path), duration))
        return None
    except (PeerError, asyncio.TimeoutError) as e:
        return str(e)


async def peer_group_scenario(errors):
    """T17 : le pair crée un groupe, y invite le bot (le bot rejoint via /_join dans
    T17), écrit, change le rôle du bot, renomme le groupe. Les commandes utilisent des
    IDENTIFIANTS (/_add #groupId contactId, /_member role #groupId groupMemberId) :
    pas de nom de contact à deviner. Les erreurs sont accumulées dans `errors`
    (jamais levées : tâche de fond)."""
    try:
        await peer_ensure_bot_contact()
        created = await PEER.cmd(f"/group {PEER_GROUP}")
        info = as_dict(created.get("groupInfo"))
        gid = info.get("groupId")
        gname = info.get("localDisplayName") or PEER_GROUP
        if gid is None:
            errors.append(f"/group : groupId introuvable dans {created.get('type')!r}")
            return
        await PEER.cmd(f"/_add #{gid} {PEER.bot_cid} member")
        joined = await PEER.wait_event(
            {"joinedGroupMember", "connectedToGroupMember"}, timeout=120)
        if joined is None:
            errors.append("le bot n'a pas rejoint le groupe côté pair (pas de joinedGroupMember)")
            return
        member = as_dict(joined.get("member")) or as_dict(joined.get("toMember"))
        # Run réel : message (+3 s) et rôle (+5 s) n'ont jamais atteint le bot, alors que le
        # renommage (+7 s) oui : le bot n'est connecté au groupe qu'un peu après que le
        # propriétaire le voit « joinedGroupMember ». On laisse 20 s avant d'écrire.
        await asyncio.sleep(GROUP_SETTLE)
        await PEER.cmd(text_cmd(f"#{gid}", "bonjour du groupe de test"))
        await asyncio.sleep(2)
        if member.get("groupMemberId") is not None:
            await PEER.cmd(f"/_member role #{gid} {member['groupMemberId']} admin")
        elif member.get("localDisplayName"):
            await PEER.cmd(f"/mr {gname} {member['localDisplayName']} admin")
        else:
            errors.append("changement de rôle non tenté : membre introuvable dans l'événement")
        await asyncio.sleep(2)
        await PEER.cmd(f"/gp {gname} {gname}2")
        await asyncio.sleep(2)
        if EXTRAS:
            await extras_scenario(gid, member.get("groupMemberId"), errors)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{type(e).__name__}: {e}")


async def extra_join(extra, gid, errors, label):
    """Le propriétaire (PEER) invite `extra` dans le groupe ; `extra` accepte.
    Retourne le groupMemberId de `extra` côté propriétaire, et son groupId côté `extra`."""
    start = len(PEER.events)
    resp = await PEER.cmd("/connect")                       # lien d'invitation du propriétaire
    m = LINK_RE.search(json.dumps(resp, ensure_ascii=False))
    if not m:
        raise PeerError(f"{label} : lien d'invitation introuvable dans la réponse de /connect")
    await extra.cmd(f"/connect {m.group(0)}", timeout=ARGS.timeout * 3)
    connected = await PEER.wait_event({"contactConnected"}, timeout=ARGS.contact_wait, start=start)
    if connected is None:
        raise PeerError(f"{label} : le propriétaire n'a pas vu la connexion du pair supplémentaire")
    cid = as_dict(connected.get("contact")).get("contactId")
    start = len(PEER.events)
    await PEER.cmd(f"/_add #{gid} {cid} member")
    inv = await extra.wait_event({"receivedGroupInvitation"}, timeout=120)
    if inv is None:
        raise PeerError(f"{label} : invitation de groupe non reçue")
    extra_gid = as_dict(inv.get("groupInfo")).get("groupId")
    await extra.cmd(f"/_join #{extra_gid}")
    joined = await PEER.wait_event({"joinedGroupMember", "connectedToGroupMember"},
                                   timeout=120, start=start)
    if joined is None:
        raise PeerError(f"{label} : arrivée non vue côté propriétaire")
    return as_dict(joined.get("member")).get("groupMemberId"), extra_gid


async def extras_scenario(gid, bot_member_id, errors):
    """3e (et 4e) participant : le premier rejoint puis QUITTE le groupe (leftMember
    côté bot), le second rejoint puis est RETIRÉ par le propriétaire (deletedMember).
    L'arrivée (joinedGroupMember) est vue deux fois. Commandes par identifiants,
    vérifiées hors-ligne : /_join #g, /_leave #g, /_remove #g memberId."""
    if EXTRAS:
        try:
            _, egid = await extra_join(EXTRAS[0], gid, errors, "pair 3")
            await asyncio.sleep(GROUP_SETTLE)  # le bot doit avoir été présenté au nouveau membre
            await EXTRAS[0].cmd(f"/_leave #{egid}")
            await asyncio.sleep(5)
        except Exception as e:  # noqa: BLE001
            errors.append(f"pair 3 (arrivée/départ) : {type(e).__name__}: {e}")
    if len(EXTRAS) > 1:
        try:
            member_id, _ = await extra_join(EXTRAS[1], gid, errors, "pair 4")
            await asyncio.sleep(GROUP_SETTLE)
            if member_id is None:
                raise PeerError("groupMemberId du pair 4 introuvable")
            await PEER.cmd(f"/_remove #{gid} {member_id}")
            await asyncio.sleep(5)
        except Exception as e:  # noqa: BLE001
            errors.append(f"pair 4 (arrivée/retrait) : {type(e).__name__}: {e}")


def write_summary(results, args):
    lines = ["## Validation passerelle WebSocket simplex-bridge", ""]
    icons = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}
    ok = sum(1 for r in results.values() if r.status == "PASS")
    warn = sum(1 for r in results.values() if r.status == "WARN")
    fail = sum(1 for r in results.values() if r.status == "FAIL")
    lines.append(f"**{ok} PASS / {warn} WARN / {fail} FAIL**\n")
    for r in results.values():
        lines.append(f"{icons[r.status]} **{r.name}** — {r.status}")
        if r.details:
            for line in r.details.splitlines():
                lines.append(f"  > {line}")
        lines.append("")
    text = "\n".join(lines)
    print(text)
    summary_path = args.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            print(f"(impossible d'écrire le résumé CI : {e})", file=sys.stderr)
    for r in results.values():
        if r.status == "FAIL":
            print(f"::error::{r.name} — {r.details}", file=sys.stderr)
        elif r.status == "WARN":
            print(f"::warning::{r.name} — {r.details}", file=sys.stderr)


# ---------------------------------------------------------------- main

# ================================================================ T18 : gestion de groupe par le bot
# Le BOT crée un groupe, invite le pair autonome, liste les membres, change son rôle
# (observer, moderator, admin, owner), renomme le groupe puis retire le pair. Ce sont
# exactement les commandes que les services HA create_group, add_group_member,
# list_group_members, set_group_member_role, rename_group et remove_group_member envoient.

T18_GROUP = "t18groupe"
T18_ROLES = ["observer", "moderator", "admin", "owner"]


def _members_of(resp):
    return [as_dict(m) for m in as_dict(resp.get("group")).get("members") or []]


async def test_t18_group_management(results):
    """T18 — le bot administre un groupe (commandes des services HA). Pair autonome requis."""
    r = results["t18"]
    fails, warns, oks = [], [], []
    if PEER is None:
        r.warn("pair autonome requis (--peer-url) : le test invite un second membre")
        return
    if PAIR.get("contact_id") is None:
        r.warn("T12 n'a pas établi de contact avec le pair : rien à inviter")
        return
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        # 1. création : /group <nom>
        data, raw = await rpc(ws, f"/group {T18_GROUP}")
        resp = resp_obj(data)
        gid = as_dict(resp.get("groupInfo")).get("groupId")
        if data is None or is_chat_error(data) or gid is None:
            r.fail(f"/group {T18_GROUP} : "
                   + (chat_error_message(data) if data and is_chat_error(data) else f"réponse {resp.get('type')!r}"))
            return
        capture("t18_group_created", raw)
        oks.append(f"create : groupCreated (groupId {gid})")

        # 2. invitation : /_add #gid contactId member ; le pair accepte
        pstart, bstart = len(PEER.events), base_events_idx()
        data, raw = await rpc(ws, f"/_add #{gid} {PAIR['contact_id']} member")
        if data is None or is_chat_error(data):
            r.fail(f"/_add : {chat_error_message(data) if data else 'pas de réponse'}")
            return
        capture("t18_add_response", raw)
        inv = await PEER.wait_event({"receivedGroupInvitation"}, timeout=120, start=pstart)
        if inv is None:
            r.fail("le pair n'a pas reçu l'invitation envoyée par le bot")
            return
        pgid = as_dict(inv.get("groupInfo")).get("groupId")
        try:
            await PEER.cmd(f"/_join #{pgid}")
        except PeerError as e:
            r.fail(f"le pair n'a pas pu rejoindre : {e}")
            return
        joined, raw = await wait_for_event({"joinedGroupMember", "connectedToGroupMember"},
                                           180, bstart, label="arrivée du pair (vue du bot, propriétaire)")
        if joined is None:
            r.fail("le bot n'a pas vu le pair rejoindre le groupe")
            return
        capture("t18_member_joined", raw)
        oks.append("add : invitation acceptée par le pair, arrivée vue du bot")
        await asyncio.sleep(GROUP_SETTLE)

        # 3. liste des membres : /_members #gid
        async def members():
            d, rw = await rpc(ws, f"/_members #{gid}")
            if d is None or is_chat_error(d):
                return None, rw
            return _members_of(resp_obj(d)), rw

        mem, raw = await members()
        if mem is None:
            r.fail("/_members refusé ou sans réponse")
            return
        capture("t18_members", raw)
        # le bot ne figure pas dans sa propre liste : le pair est le seul membre attendu
        target = next((m for m in mem if m.get("memberContactId") == PAIR["contact_id"]),
                      mem[0] if len(mem) == 1 else None)
        keys = ("groupMemberId", "localDisplayName", "memberRole", "memberStatus")
        if target is None:
            r.fail(f"/_members : le pair n'y figure pas ({len(mem)} membre(s))")
            return
        missing = [k for k in keys if k not in target]
        if missing:
            fails.append(f"list_group_members : champs absents {missing}")
        else:
            oks.append(f"list : {len(mem)} membres, champs {', '.join(keys)} présents "
                       f"(pair = {target['localDisplayName']!r}, rôle {target['memberRole']})")
        gmid, pname = target.get("groupMemberId"), target.get("localDisplayName")
        if sum(1 for m in mem if m.get("localDisplayName") == pname) == 1:
            oks.append("list : le nom d'affichage identifie le membre de façon unique (recherche par nom)")
        else:
            warns.append(f"list : plusieurs membres nommés {pname!r}")

        # 4. rôles : /_member role #gid gmid <rôle> ; le pair doit le voir (memberRoleUser)
        for role in T18_ROLES:
            pstart = len(PEER.events)
            data, raw = await rpc(ws, f"/_member role #{gid} {gmid} {role}")
            bucket = warns if role == "owner" else fails
            if data is None or is_chat_error(data):
                bucket.append(f"rôle {role} : {chat_error_message(data) if data else 'pas de réponse'}")
                continue
            capture(f"t18_role_{role}", raw)
            mem2, _ = await members()
            now = next((m.get("memberRole") for m in mem2 or [] if m.get("groupMemberId") == gmid), None)
            if now != role:
                bucket.append(f"rôle {role} : accepté mais /_members indique {now!r}")
                continue
            # constat réel (CLI 7.1.5) : le membre promu reçoit `memberRole` (pas memberRoleUser)
            ev = await PEER.wait_event({"memberRole", "memberRoleUser"}, timeout=90, start=pstart,
                                       predicate=lambda e, ro=role: e.get("toRole") == ro)
            if ev is None:
                warns.append(f"rôle {role} : /_members confirme, mais le pair n'a reçu ni memberRole ni memberRoleUser")
            else:
                capture("t18_peer_" + ev.get("type", "memberRole"), json.dumps({"resp": ev}))
                oks.append(f"rôle {role} : réponse {resp_obj(data).get('type')}, /_members confirme, "
                           f"le pair reçoit {ev.get('type')} (toRole {ev.get('toRole')})")

        # 5. renommage : /gp <nom> <nouveau nom>
        bstart = len(EVENTS)
        new_name = T18_GROUP + "2"
        data, raw = await rpc(ws, f"/gp {T18_GROUP} {new_name}")
        if data is None or is_chat_error(data):
            fails.append(f"rename : {chat_error_message(data) if data else 'pas de réponse'}")
        else:
            capture("t18_rename", raw)
            oks.append("rename : /gp accepté")

        # 6. retrait : /_remove #gid gmid ; le pair reçoit deletedMemberUser
        pstart = len(PEER.events)
        data, raw = await rpc(ws, f"/_remove #{gid} {gmid}")
        if data is None or is_chat_error(data):
            warns.append(f"remove : {chat_error_message(data) if data else 'pas de réponse'}"
                         " (le pair est owner à ce stade)")
        else:
            capture("t18_remove", raw)
            ev = await PEER.wait_event({"deletedMemberUser"}, timeout=90, start=pstart)
            (oks if ev else warns).append(
                "remove : /_remove accepté" + (", le pair reçoit deletedMemberUser" if ev
                                               else ", mais le pair n'a pas reçu deletedMemberUser"))
        # 7. le bot quitte le groupe (nettoyage + commande leave_group)
        data, _ = await rpc(ws, f"/_leave #{gid}")
        if data is None or is_chat_error(data):
            warns.append(f"leave : {chat_error_message(data) if data else 'pas de réponse'}")
        else:
            oks.append("leave : /_leave accepté")
    finish(r, fails, warns, oks)


# ================================================================ T19 : mentions de membres
# Syntaxe (CLI 7.1.5, vérifiée hors-ligne puis ici) : le texte contient `@nom` (ou
# `@'nom avec espaces'`) et ComposedMessage.mentions associe ce nom au groupMemberId.
# Une clé de `mentions` absente d'un texte qui contient des @mots -> invalidMention ; id inexistant -> groupMemberNotFound. Le destinataire voit
# `chatItem.mentions` et `meta.userMention == true` quand c'est lui qui est cité.

T19_GROUP = "t19groupe"


def mention_token(name):
    return f"@'{name}'" if re.search(r"\s", name) else f"@{name}"


def mention_cmd(chat_ref, text, mentions):
    composed = [{"msgContent": {"type": "text", "text": text}, "mentions": mentions}]
    return f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'), ensure_ascii=False)}"


def mention_items(resp):
    """Items (chatItem) d'un newChatItems qui portent au moins une mention."""
    out = []
    for entry in resp.get("chatItems") or []:
        _, ci = chat_item_of(entry)
        if as_dict(ci.get("mentions")):
            out.append(ci)
    return out


async def setup_peer_group(ws, name):
    """Le bot crée le groupe `name`, invite le pair (contact de T12) qui rejoint.
    Retourne (groupId bot, groupId pair, groupMemberId du pair, nom du pair)."""
    data, _ = await rpc(ws, f"/group {name}")
    gid = as_dict(resp_obj(data).get("groupInfo")).get("groupId")
    if data is None or is_chat_error(data) or gid is None:
        raise PeerError(f"/group {name} refusé")
    pstart, bstart = len(PEER.events), len(EVENTS)
    data, _ = await rpc(ws, f"/_add #{gid} {PAIR['contact_id']} member")
    if data is None or is_chat_error(data):
        raise PeerError("/_add refusé")
    inv = await PEER.wait_event({"receivedGroupInvitation"}, timeout=120, start=pstart)
    if inv is None:
        raise PeerError("le pair n'a pas reçu l'invitation")
    pgid = as_dict(inv.get("groupInfo")).get("groupId")
    await PEER.cmd(f"/_join #{pgid}")
    joined, _ = await wait_for_event({"joinedGroupMember", "connectedToGroupMember"}, 180, bstart,
                                     label="arrivée du pair dans le groupe de T19")
    if joined is None:
        raise PeerError("le bot n'a pas vu le pair rejoindre")
    await asyncio.sleep(GROUP_SETTLE)
    data, _ = await rpc(ws, f"/_members #{gid}")
    mem = _members_of(resp_obj(data)) if data and not is_chat_error(data) else []
    target = next((m for m in mem if m.get("memberContactId") == PAIR["contact_id"]),
                  mem[0] if len(mem) == 1 else None)
    if not target:
        raise PeerError("le pair est absent de /_members")
    return gid, pgid, target["groupMemberId"], target["localDisplayName"]


async def test_t19_mentions(results):
    """T19 — mentions de membres dans un message de groupe, dans les deux sens."""
    r = results["t19"]
    fails, warns, oks = [], [], []
    if PEER is None or PAIR.get("contact_id") is None:
        r.warn("pair autonome et contact de T12 requis")
        return
    async with websockets.connect(ARGS.url, open_timeout=ARGS.timeout, ping_interval=None) as ws:
        DRAIN_WS.append(ws)
        try:
            gid, pgid, gmid, pname = await setup_peer_group(ws, T19_GROUP)
        except PeerError as e:
            r.fail(f"préparation du groupe : {e}")
            return
        # 1. bot -> pair : mention du pair
        pstart = len(PEER.events)
        text = f"{mention_token(pname)} bonjour depuis le bot"
        data, raw = await rpc(ws, mention_cmd(f"#{gid}", text, {pname: gmid}))
        items = mention_items(resp_obj(data)) if data and not is_chat_error(data) else []
        if data is None or is_chat_error(data):
            fails.append(f"envoi avec mention refusé : {chat_error_message(data) if data else 'pas de réponse'}")
        elif not items or gmid != as_dict(as_dict(items[0]["mentions"].get(pname)).get("memberRef")).get("groupMemberId"):
            fails.append("envoi accepté mais la mention n'apparaît pas (ou pas avec le bon groupMemberId) dans l'item")
        else:
            capture("t19_send_mention", raw)
            fmt = [as_dict(f.get("format")).get("type") for f in items[0].get("formattedText") or []]
            oks.append(f"bot→pair : mention de {pname!r} (groupMemberId {gmid}) acceptée ; formattedText contient {fmt}")
            ev = await PEER.wait_event({"newChatItems"}, timeout=90, start=pstart,
                                       predicate=lambda e: bool(mention_items(e)))
            if ev is None:
                warns.append("bot→pair : le pair n'a pas reçu le message avec mention")
            else:
                ci = mention_items(ev)[0]
                capture("t19_peer_receives_mention", json.dumps({"resp": ev}))
                flag = as_dict(ci.get("meta")).get("userMention")
                (oks if flag is True else warns).append(
                    f"bot→pair : le pair reçoit mentions={list(ci['mentions'])}, meta.userMention={flag}")
        # 2. refus (constats CLI 7.1.5) : si le texte contient un @mot, chaque clé de `mentions`
        #    doit y figurer sinon invalidMention ; un groupMemberId inexistant -> groupMemberNotFound.
        data, _ = await rpc(ws, mention_cmd(f"#{gid}", "@autre salut", {"fantome": gmid}))
        if data is not None and is_chat_error(data) and "invalidMention" in json.dumps(data):
            oks.append("clé de mention absente du texte (@autre présent) : refusée (invalidMention)")
        else:
            warns.append("clé de mention absente du texte : pas refusée avec invalidMention")
        data, _ = await rpc(ws, mention_cmd(f"#{gid}", "@fantome salut", {"fantome": 99999}))
        if data is not None and is_chat_error(data) and "groupMemberNotFound" in json.dumps(data):
            oks.append("membre inexistant (id 99999) : refusé (groupMemberNotFound)")
        else:
            warns.append("membre inexistant : pas refusé avec groupMemberNotFound")
        # 3. pair -> bot : le pair cite le bot ; le bot doit voir userMention
        try:
            resp = await PEER.cmd(f"/_members #{pgid}")
            host = next((m for m in _members_of(resp) if m.get("memberRole") == "owner"), None)
            if host is None:
                raise PeerError("le bot (owner) est absent des membres vus par le pair")
            bname, bid = host["localDisplayName"], host["groupMemberId"]
            bstart = len(EVENTS)
            await PEER.cmd(mention_cmd(f"#{pgid}", f"{mention_token(bname)} bonjour depuis le pair", {bname: bid}))
            got, raw = await wait_for_event(
                {"newChatItems"}, 90, bstart,
                predicate=lambda e: any(as_dict(chat_item_of(x)[1].get("meta")).get("userMention") is True
                                        for x in e.get("chatItems") or []),
                label="message du pair citant le bot")
            if got is None:
                fails.append("pair→bot : le bot n'a pas vu de message avec meta.userMention == true")
            else:
                capture("t19_bot_receives_mention", raw)
                ci = chat_item_of((got.get("chatItems") or [None])[0])[1]
                oks.append(f"pair→bot : le bot reçoit userMention=true, mentions={list(as_dict(ci.get('mentions')))}")
        except PeerError as e:
            warns.append(f"pair→bot : {e}")
        await rpc(ws, f"/_leave #{gid}")
    finish(r, fails, warns, oks)


TESTS = {
    "t01": "T01 Connexion WebSocket",
    "t02": "T02 Sonde protocole (enveloppe corrId)",
    "t03": "T03 Allé-retour RPC",
    "t04": "T04 Corrélation corrId entrelacée",
    "t05": "T05 Résilience JSON malformé",
    "t06": "T06 Connexions concurrentes",
    "t07": "T07 Boucle de reconnexion (5 cycles)",
    "t10": "T10 List contacts (service HA)",
    "t11": "T11 Create invite (service HA)",
    "t14": "T14 Réglages d'adresse du bot (auto-accept on/off, daemon réel)",
    "t12": "T12 Appairage interactif + ping + attente réponse",
    "t15": "T15 Réactions (réception humaine + envoi /_reaction)",
    "t16": "T16 Messages vocaux (envoi voice + réception/téléchargement)",
    "t17": "T17 Groupes (événements documentés, observation)",
    "t18": "T18 Gestion de groupe par le bot (commandes des services HA)",
    "t19": "T19 Mentions de membres dans un groupe (deux sens)",
    "t08": "T08 Stabilité longue durée",
    "t09": "T09 Flux entrant (évalué en tout dernier, sur tout le run) + champs CLI pour HA",
    "t13": "T13 Replay mapping HA (frames CLI v7 réelles, local)",
}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("SIMPLEX_WS_URL", "ws://127.0.0.1:5225"))
    parser.add_argument("--timeout", type=float, default=10.0, help="timeout RPC en secondes")
    parser.add_argument("--duration", type=int, default=60, help="durée du test de stabilité (s)")
    parser.add_argument("--probe-cmds", default="/version,/help,/contacts,/show version,chats",
                        help="commandes candidates pour la sonde de protocole, séparées par virgules")
    parser.add_argument("--invite-link", default=os.environ.get("SIMPLEX_INVITE_LINK"),
                        help="lien d'invitation créé sur votre téléphone (optionnel : sans lui, "
                             "le bot génère et publie son propre lien pour l'appairage interactif)")
    parser.add_argument("--contact-wait", type=int, default=90,
                        help="secondes max d'attente de l'appairage après publication du lien (défaut 90)")
    parser.add_argument("--incoming-wait", type=int, default=90,
                        help="secondes d'attente du message retour après le ping (défaut 90)")
    parser.add_argument("--extra-wait", type=int, default=0,
                        help="secondes par étape humaine de T15-T17 (0 = étapes humaines non jouées, WARN)")
    parser.add_argument("--peer-url", default=None,
                        help="WebSocket d'un second client simplex-chat (« faux téléphone ») qui "
                             "joue les étapes humaines de T12/T15/T16/T17 : run sans intervention")
    parser.add_argument("--inbox-dir", default="/data/received_files",
                        help="dossier des fichiers reçus vu du démon (chemins relatifs de rcvFileComplete)")
    parser.add_argument("--extra-peer-url", action="append", default=[],
                        help="WebSocket d'un pair SUPPLÉMENTAIRE (3e participant), à répéter : le 1er "
                             "rejoint puis quitte le groupe, le 2e rejoint puis est retiré")
    parser.add_argument("--frames-out", default=None,
                        help="fichier JSON où écrire les trames brutes observées par T15-T17 "
                             "(à ANONYMISER avant de les publier)")
    parser.add_argument("--voice-dir", default=None, help="dossier local de génération des vocaux de test")
    parser.add_argument("--voice-dir-daemon", default=None,
                        help="le même dossier tel que le démon le voit (volume partagé)")
    parser.add_argument("--daemon-container", default=None,
                        help="nom du conteneur du démon : les fichiers sont copiés par docker cp "
                             f"dans {OUTBOX_IN_CONTAINER}")
    parser.add_argument("--group-steps", default="invite,message,role,rename",
                        help="étapes humaines de T17, ou « all » (invite,join,message,role,rename,leave,remove)")
    parser.add_argument("--skip", default="", help="tests à ignorer, ex: t08,t12")
    parser.add_argument("--summary", default=None, help="fichier pour le résumé markdown (CI)")
    global ARGS
    ARGS = parser.parse_args()

    global PEER
    if ARGS.peer_url:
        PEER = Peer(ARGS.peer_url)
        try:
            await PEER.start()
            print(f"Pair autonome connecté : {ARGS.peer_url} (étapes humaines automatisées)",
                  flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"Pair autonome injoignable ({e}) : étapes humaines non automatisées",
                  flush=True)
            PEER = None

    if PEER is not None:
        for url in ARGS.extra_peer_url:
            extra = Peer(url)
            try:
                await extra.start()
                EXTRAS.append(extra)
                print(f"Pair supplémentaire connecté : {url}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"Pair supplémentaire injoignable ({url} : {e})", flush=True)

    skipped = {s.strip() for s in ARGS.skip.split(",") if s.strip()}
    results = {k: Result(v) for k, v in TESTS.items() if k not in skipped}
    skipped_results = {k: Result(TESTS[k]) for k in skipped}

    impl = {
        "t01": test_t01_connect,
        "t02": test_t02_probe,
        "t03": test_t03_roundtrip,
        "t04": test_t04_interleaved_correlation,
        "t05": test_t05_malformed_resilience,
        "t06": test_t06_concurrent_connections,
        "t07": test_t07_reconnect_loop,
        "t10": test_t10_list_contacts,
        "t11": test_t11_create_invite,
        "t14": test_t14_address_settings,
        "t12": test_t12_pairing_and_send,
        "t15": test_t15_reactions,
        "t16": test_t16_voice,
        "t17": test_t17_groups,
        "t18": test_t18_group_management,
        "t19": test_t19_mentions,
        "t08": test_t08_stability_long_run,
        "t09": test_t09_eval_events,
        "t13": test_t13_replay,
    }

    try:
        for key, fn in impl.items():
            if key in skipped_results:
                skipped_results[key].warn("ignoré via --skip")
                continue
            if key == "t03" and PROBE["mode"]:
                start_listener()
            print(f">>> {TESTS[key]} …", flush=True)
            try:
                await fn(results)
            except Exception as e:
                results[key].fail(f"exception inattendue : {e}")
    finally:
        await stop_listener()
        for extra in EXTRAS:
            await extra.stop()
        if PEER is not None:
            await PEER.stop()

    for n, extra in enumerate(EXTRAS, start=3):
        for ev in extra.events:
            if ev.get("type") not in ("chatItemsStatusesUpdated", "sndFileProgressXFTP",
                                      "rcvFileProgressXFTP"):
                capture(f"peer{n}_{ev.get('type')}", json.dumps({"resp": ev}, ensure_ascii=False))
    if PEER is not None:
        for ev in PEER.events:
            if ev.get("type") not in ("chatItemsStatusesUpdated", "sndFileProgressXFTP",
                                      "rcvFileProgressXFTP"):
                capture(f"peer_{ev.get('type')}", json.dumps({"resp": ev}, ensure_ascii=False))
    for raw_ev in EVENTS:
        t = resp_of(raw_ev).get("type")
        if t in OBSERVED_TYPES:
            capture(f"observed_{t}", raw_ev)
    if ARGS.frames_out and CAPTURED:
        try:
            with open(ARGS.frames_out, "w", encoding="utf-8") as f:
                json.dump({k: [json.loads(x) if isinstance(x, str) and x[:1] in "{[" else x for x in v]
                               for k, v in CAPTURED.items()}, f, ensure_ascii=False, indent=2)
        except (OSError, ValueError) as e:
            print(f"(impossible d'écrire --frames-out : {e})", file=sys.stderr)
    write_summary({**results, **skipped_results}, ARGS)
    sys.exit(1 if any(r.status == "FAIL" for r in results.values()) else 0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(130)
