# Spécification des tests T15–T17 — réactions, messages vocaux, groupes

Cible : SimpleX CLI **7.1.5** · bridge `simplex-bridge` · intégration `SimpleX-Chat_HA`
Statut : brouillon à relire. Aucun code écrit : la structure interne de `tests/ws-validate.py` n'a pas été lue, cette spec reste donc indépendante de l'implémentation. Elle suit le format existant : protocole RPC `{"corrId","cmd"}` en mode chaîne, mêmes statuts PASS / WARN / FAIL, appairage interactif via le lien publié par T12.

## 0. Principes

1. **Observer avant d'affirmer.** Chaque test commence par capturer des trames réelles du CLI. Les assertions portent sur ce qui est documenté (champ `type`, présence des objets), jamais sur un format deviné.
2. **Réutiliser plutôt que reconstruire.** Pour envoyer une réaction, le test réinjecte l'objet `reaction` reçu du téléphone tel quel. Aucun format emoji n'est supposé.
3. **Statut WARN** quand l'action humaine n'a pas eu lieu dans la fenêtre prévue (comme T09), jamais FAIL.
4. **Toutes les trames capturées** sont écrites dans `tests/data/cli_v7_1_5_frames.json`, artefact de la CI. Elles remplaceront les trames 7.1.4.0 de l'intégration.

## 1. Références officielles utilisées

| Élément | Source |
|---|---|
| Événements `chatItemReaction` (champs `added`, `reaction`), `newChatItems`, `chatItemUpdated`, `chatItemsDeleted` | `bots/api/EVENTS.md` |
| Événements de groupe : `receivedGroupInvitation`, `userJoinedGroup`, `joinedGroupMember`, `memberRole`, `deletedMember`, `leftMember`, `deletedMemberUser`, `groupUpdated`, `groupDeleted`, `groupChatItemsDeleted` | `bots/api/EVENTS.md` |
| Événements de fichier : `rcvFileDescrReady`, `rcvFileStart`, `rcvFileComplete`, `sndFileCompleteXFTP`, `rcvFileError`, `sndFileError` | `bots/api/EVENTS.md` |
| Envoi : `/_send <sendRef>[ live=on][ ttl=<n>][ sign=on] json <composedMessages>` | `bots/api/COMMANDS.md` (stable) |
| Réaction : `/_reaction <chatRef> <chatItemId> on\|off <json(reaction)>` | `bots/api/COMMANDS.md` (stable) |
| Vocal : message composé avec `fileSource.filePath` et `msgContent` de type `voice` (`text` vide, `duration` en secondes), AAC en `.m4a` | Réponse d'un contributeur sur l'issue #5076, étiquetée « AI answer » : **à confirmer par T16** |
| Référence de chat : `@<id>` pour un contact, `#<id>` pour un groupe | même issue |

## 2. Inconnues à lever (une par test)

| # | Inconnue | Levée par |
|---|---|---|
| U1 | Forme exacte de l'objet `reaction` (emoji) | T15, capture puis réinjection |
| U2 | Les vocaux reçus sont-ils téléchargés automatiquement ou faut-il `ReceiveFile` ? | T16-B |
| U3 | Chemin relatif de fichier résolu contre le dossier de fichiers ? | T16-A (variante) |
| U4 | Codecs lus par les apps mobiles autres que l'AAC | T16-A (matrice informative) |
| U5 | Syntaxe des commandes de gestion de groupe (créer, inviter, rôle, retirer) | Hors périmètre de T17, qui n'observe que les événements |
| U6 | Syntaxe des mentions | Reporté après T17 |

## 3. T15 — Réactions (aller-retour)

**Préconditions** : contact appairé (T12) ; le bot a envoyé le ping de validation et en a retenu le `chatItemId` (lu dans la réponse `newChatItems`).

**T15-A, réception (humain)**
1. Invite affichée : « Réagissez au message de validation avec un emoji de votre choix ».
2. Attendre un événement `chatItemReaction` (fenêtre 90 s, comme T09).
3. Assertions :
   - `added == true`
   - `reaction` présent
   - l'élément ciblé est bien le ping envoyé (identifiant comparé)
4. Sauvegarder la trame (résout U1).
5. Invite : « Retirez votre réaction ». Attendre `chatItemReaction` avec `added == false`.

**T15-B, envoi (automatique)**
1. Envoyer `/_reaction @<contactId> <pingItemId> on <reaction capturée en T15-A>`.
2. Attendre la réponse de type `chatItemReaction` avec `added == true`.
3. Envoyer la même commande avec `off`, attendre `added == false`.

**Verdicts** : PASS si A et B passent. WARN si le téléphone n'a pas réagi dans la fenêtre : B est alors ignoré, faute d'objet `reaction`, et signalé comme tel. FAIL si une réponse a un autre `type` ou si `added` est incohérent.

**Lien intégration** : événement HA `simplex_reaction_received` avec le champ `added`, et service `simplex.send_reaction`.

## 4. T16 — Messages vocaux

**Préparation** : générer un fichier de 2 s sans dépendance réseau, par exemple `ffmpeg -f lavfi -i "sine=frequency=440:duration=2" -c:a aac /config/simplex_outbox/t16.m4a`. Le fichier doit être lisible par l'utilisateur du démon (`PUID:PGID`).

**T16-A, envoi**
1. Envoyer `/_send @<contactId> json [{"fileSource":{"filePath":"<chemin absolu>"},"msgContent":{"type":"voice","text":"","duration":2},"mentions":{}}]`.
2. Assertions sur la réponse `newChatItems` : contenu de type `voice`, durée de 2 s, fichier présent.
3. Attendre `sndFileCompleteXFTP` (timeout configurable). Sans lui, WARN : l'envoi est accepté mais l'envoi du fichier n'est pas confirmé.
4. Confirmation humaine : « Le vocal est-il lisible dans l'app ? » (affichée dans le résumé de run).
5. Variante U3 : même envoi avec un chemin relatif. Résultat informatif uniquement.
6. Matrice U4 (informative, jamais FAIL) : envoyer un `.ogg` Opus et un `.mp3`. Noter lesquels sont lisibles.

**T16-B, réception (humain)**
1. Invite : « Envoyez un message vocal ».
2. Attendre `newChatItems` avec contenu de type `voice`. Relever la durée.
3. Observer pendant 30 s : `rcvFileDescrReady`, `rcvFileStart`, `rcvFileComplete` arrivent-ils sans commande ?
   - Oui : U2 = automatique.
   - Non : envoyer `ReceiveFile` (syntaxe prise dans `COMMANDS.md` au moment de l'écriture du test), puis réobserver. U2 = explicite.
4. Vérifier que le fichier est dans `simplex-inbox`, avec les droits lecture groupe et autres (umask 0022 du bridge).

**Verdicts** : PASS si A passe et si B reçoit le fichier lisible. WARN en cas d'absence d'action humaine ou d'absence de confirmation d'envoi XFTP. FAIL si le fichier reçu n'est pas lisible par un autre utilisateur, ou en cas d'événement `rcvFileError` ou `sndFileError`.

**Lien intégration** : service `simplex.send_voice` (fichier du dossier outbox, durée calculée avec ffprobe), événement avec la durée, pont TTS.

## 5. T17 — Groupes (mode observation)

Aucune commande de gestion de groupe n'est supposée (U5). Le test observe uniquement des événements provoqués depuis le téléphone.

**Préconditions** : un groupe existe dans l'app du testeur, et le bot est invité ou ajouté pendant le run.

Étapes guidées, chacune avec fenêtre de 90 s :

| Étape (humain) | Événement attendu | Assertions |
|---|---|---|
| Inviter le bot dans un groupe | `receivedGroupInvitation` ou `userJoinedGroup` | présence de `groupInfo` |
| Un autre membre rejoint (si possible) | `joinedGroupMember` | `groupInfo` et `member` |
| Écrire dans le groupe | `newChatItems` | conversation de type groupe, expéditeur identifiable (nom d'affichage) |
| Changer le rôle d'un membre | `memberRole` | `byMember`, `member`, `fromRole`, `toRole` |
| Un membre quitte | `leftMember` | `member` |
| Retirer un membre | `deletedMember` | `byMember`, `deletedMember` |
| Renommer le groupe | `groupUpdated` | `fromGroup`, `toGroup` |

Puis envoi automatique dans le groupe : `/_send #<groupId> json [{"msgContent":{"type":"text","text":"ping groupe"},"mentions":{}}]`, avec attente d'une réponse `newChatItems`.

**Verdicts** : PASS pour chaque événement observé dont la structure correspond. WARN pour chaque étape non jouée. FAIL si un événement apparaît avec un `type` attendu mais sans les objets documentés.

**Lien intégration** : un appareil par groupe, événements de membres, expéditeur dans l'événement de message entrant.

## 6. Côté intégration (SimpleX-Chat_HA)

- Remplacer `tests/data/cli_v7_replay_frames.json` par la capture 7.1.5, en gardant l'ancienne en lecture seule pour la rétrocompatibilité.
- Ajouter des cas de `mapping.py` pour : réaction ajoutée / retirée, message vocal entrant, message de groupe avec expéditeur, chacun des événements de membre.
- Mettre à jour `development.md` (version CLI 7.1.5), les deux README et `DOCKER.md` (image épinglée sur la version 7.1.5 du bridge).

## 7. Côté bridge (simplex-bridge)

- Nouvelle baseline `docs/validation-baseline.md` (CLI 7.1.5), avec ligne T15 à T17 dans le tableau « Interaction HA ».
- Ajouter `ffmpeg` à l'étape CI qui génère le fichier de T16, ou le générer en Python pur (WAV puis conversion). À trancher selon l'image.
- Rappeler dans le README le point `SIMPLEX_MARK_READ` signalé plus tôt.

## 8. Ordre de réalisation proposé

1. T15 (le plus simple, résout U1).
2. T16-A puis T16-B (résout U2 à U4).
3. T17 (dépend d'un testeur humain disponible).
4. Mise à jour des trames et des tests de mapping de l'intégration.
5. Développement des services, événements et cartes, dans l'ordre de la roadmap (groupes, réactions, vocaux).
