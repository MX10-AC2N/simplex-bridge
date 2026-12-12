# Baseline de validation — CLI 7.1.5 (T01–T17)

**Statut : CERTIFIÉE** (run de référence vert + 2 runs supplémentaires verts, signalés par le mainteneur) — résultat figé, non re-run automatiquement.
La baseline du CLI 7.1.4.0 (`docs/validation-baseline.md`, T01–T14) reste intacte et immuable.

**Date du run :** 2026-12-10
**Run de référence (immuable) :** https://github.com/MX10-AC2N/simplex-bridge/actions/runs/48508188135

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
| T18 | Gestion de groupe par le bot : `/group`, `/_add`, `/_members` (champs et recherche par nom), `/_member role` observer, moderator, admin, owner (le pair reçoit `memberRole`), `/gp`, `/_remove`, `/_leave` | ✅ (1 run : https://github.com/MX10-AC2N/simplex-bridge/actions/runs/48730973166, **18 PASS / 0 WARN / 0 FAIL**) |
| T19 | Mentions de membres dans un groupe, dans les deux sens : `mentions` + `@nom` (nom avec espace entre quotes), `meta.userMention` ; refus `invalidMention` (clé absente du texte) et `groupMemberNotFound` (id inexistant) | ✅ (1 run : https://github.com/MX10-AC2N/simplex-bridge/actions/runs/48961880857, **19 PASS / 0 WARN / 0 FAIL**) |
| T08 | Stabilité 60 s : 12 RPC sans perte | ✅ |
| T09 | Flux entrant (63 événements) | ✅ |
| T13 | Replay du mapping HA sur frames réelles | ✅ |

## Réserves (à lire avant de s'y fier)

- **Stabilité : 3 runs verts** (le run de référence et deux relances, 17 PASS / 0 WARN / 0 FAIL
  d'après le mainteneur). Les détails ci-dessus proviennent du run analysé le 2026-12-10 ; les
  logs des deux relances n'ont pas été relus ici.
- **Les « téléphones » sont des démons simplex-chat pilotés par le test**, pas l'app mobile :
  ils prouvent le protocole, pas le comportement de l'app (lecture d'un vocal, notifications…).
- **Le CLI ne diffuse un événement qu'à UNE connexion WebSocket** (constat de ce run) : un
  client qui ouvre plusieurs connexions peut en perdre. Le bridge et HA n'en utilisent qu'une.
- `memberRoleUser` n'a jamais été observé : le membre promu reçoit `memberRole`, et la réponse de l'auteur est `membersRoleUser`.
- T18 et T19 sont chacun certifiés sur un seul run (18 PASS, puis 19 PASS) ; la référence T01–T17 reste le run 48508188135. Le dernier run complet (48961880857) passe les 19 tests.
- Chaque run CI crée une identité de bot neuve (volume détruit) ; la production garde son volume.
