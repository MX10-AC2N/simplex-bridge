# Baseline de validation — CLI 7.1.5 (T01–T17)

**Statut : CERTIFIÉE sur un run** — résultat figé, non re-run automatiquement.
La baseline du CLI 7.1.4.0 (`docs/validation-baseline.md`, T01–T14) reste intacte et immuable.

**Date du run :** 2026-12-10
**Run de référence (immuable) :** `https://github.com/MX10-AC2N/simplex-bridge/actions/runs/<RUN_ID>/job/131118934687`
(identifiant de job relevé dans l'archive de logs ; compléter `<RUN_ID>` avec l'identifiant du run, visible dans l'URL de l'exécution.)

| Paramètre | Valeur |
|---|---|
| Résultat | **17 PASS / 0 WARN / 0 FAIL** |
| CLI SimpleX | 7.1.5.0 |
| simplexmq | 7.1.1.0 |
| `websockets` (Python) | 17.4 (épinglé) |
| Mode | `ws-validation.yml`, pair autonome (`peer=true`) |

## Résultats

| Test | Ce que ça certifie pour HA | Statut |
|---|---|---|
| T01–T07 | Connexion, enveloppe `{"corrId","cmd"}`, RPC corrélé, corrId entrelacés, JSON malformé, connexions concurrentes, 5 reconnexions | ✅ |
| T10 / T11 | `list_contacts`, `create_invite` (lien propre) | ✅ |
| T14 | Réglages d'adresse du bot (auto-accept on/off) | ✅ |
| T12 | Appairage + ping + réponse texte du pair | ✅ |
| T15 | Réaction reçue (👍) ; `/_reaction` on et off acceptés | ✅ |
| T16 | Vocal envoyé (`.m4a`, `.ogg`, `.mp3`) et reçu ; `/fr` explicite ; fichier en mode 644 | ✅ |
| T17 | Invitation, jointure (`/_join`), message de groupe, `memberRole`, `groupUpdated`, `joinedGroupMemberConnecting`, `leftMember`, `deletedMember` | ✅ |
| T08 | Stabilité 60 s : 12 RPC sans perte | ✅ |
| T09 | Flux entrant (63 événements) | ✅ |
| T13 | Replay du mapping HA sur frames réelles | ✅ |

## Réserves (à lire avant de s'y fier)

- **Un seul run vert.** La stabilité n'est pas démontrée : trois défauts du test (écoute
  des événements) ont été corrigés juste avant ce run. Relancer deux ou trois fois pour
  confirmer avant d'en faire une référence de non-régression.
- **Les « téléphones » sont des démons simplex-chat pilotés par le test**, pas l'app mobile :
  ils prouvent le protocole, pas le comportement de l'app (lecture d'un vocal, notifications…).
- **Le CLI ne diffuse un événement qu'à UNE connexion WebSocket** (constat de ce run) : un
  client qui ouvre plusieurs connexions peut en perdre. Le bridge et HA n'en utilisent qu'une.
- `memberRoleUser` (rôle du bot lui-même) n'a pas encore été capturé en réel.
- Chaque run CI crée une identité de bot neuve (volume détruit) ; la production garde son volume.
