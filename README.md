<p align="center">
  <img src="public/logo-light.svg" alt="Coulisseo" height="64" />
</p>

<p align="center">
  <a href="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/ci.yml">
    <img alt="CI — tests, typage et build" src="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/ci.yml/badge.svg" />
  </a>
  <a href="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/deploy-pages.yml">
    <img alt="Déploiement — GitHub Pages" src="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/deploy-pages.yml/badge.svg" />
  </a>
  <a href="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/suivi-baremes.yml">
    <img alt="Suivi des barèmes" src="https://github.com/MX10-AC2N/Coulisseo/actions/workflows/suivi-baremes.yml/badge.svg" />
  </a>
</p>

# Coulisseo

**Le tableau de bord de l'intermittent du spectacle.** Suivi du droit, anticipation du réexamen,
module fiscal complet et dossier imprimable — annexes 8 et 10.

Démo : **https://mx10-ac2n.github.io/Coulisseo/** · Code : **https://github.com/MX10-AC2N/Coulisseo**

Application installable (PWA) : elle fonctionne hors connexion, sur téléphone comme sur poste.

Rien ne sort de votre navigateur : pas de compte, pas de serveur, pas de traqueur.

---

## Ce que ça fait

| | |
|---|---|
| **Tableau de bord** | État du droit, jours restants, allocation journalière, heures des 507 h, revenus nets mois par mois, prochaines échéances. |
| **Actions** | La liste à faire : ce que le calcul signale, ce que vous ajoutez, ce que vous avez traité. Elle survit à la fermeture de l'application. |
| **Réexamen** | Projecte sur 24 mois le moment où le seuil des 507 h ne serait plus atteint, et chiffre le contrat qu'il vous faudrait pour le préserver. |
| **Comparateur** | Deux contrats envisagés comparés côte à côte, et leur cumul : AJ du prochain droit, écart par jour, gain sur 12 mois. |
| **Fiscalité** | Frais réels ou abattement, montants ARE à reporter, CESU et vigilance, calendrier des échéances — avec les cases de la déclaration. |
| **Dossier** | Votre situation mise en page comme une feuille A4, prête à imprimer ou à exporter en PDF. |
| **Données** | Tout est stocké dans votre navigateur. Exportez en JSON pour le sauvegarder, importez-le sur un autre poste. Collez un relevé de périodes d'activité pour pré-remplir vos contrats. |

Détail de chaque écran : [docs/MODE-EMPLOI.md](docs/MODE-EMPLOI.md).

Le code est couvert par **156 tests** : 143 tests unitaires sur le moteur de calcul (les exemples
chiffrés du guide France Travail), et 13 scénarios de bout en bout qui pilotent le build de
production comme un utilisateur — navigation, saisie, import d'activité, comparateur, recherche,
export. La CI les exécute à chaque push, et rien n'est publié sur GitHub Pages si l'un échoue.

## Les montants utilisés

Ces valeurs sont **contrôlées automatiquement** chaque semaine par le workflow
[*Suivi des barèmes*](docs/SOURCES.md#contrôle-automatique) : il compare le code aux sources
officielles et ouvre une issue dès qu'une valeur change.

| Montant | Valeur | Depuis | Source |
|---|---|---|---|
| SMIC horaire brut | 12,51 € | 1er décembre 2026 | décret du 25 novembre 2026 |
| Plafond mensuel de la sécurité sociale | 4 005 € | 1er janvier 2026 | arrêté du 22 décembre 2025 |
| Allocation journalière minimale (base A + B + C) | 31,96 € | 1er juillet 2023 | Unédic |
| Plancher de l'AJ | 38 € (annexe 8) · 44 € (annexe 10) | — | Unédic |
| Allocation journalière maximale | 181,18 € | 1er janvier 2026 | Unédic, *Paramètres utiles* juillet 2026 |

> Les montants sont **indicatifs** : seule votre notification de France Travail fait foi.

## En 3 minutes

1. **Saisissez vos contrats** (page *Contrats*) : dates, type, volume d'heures, salaire brut — ou
   collez un relevé de périodes d'activité et laissez l'application le découper.
2. **Suivez votre droit** (page *Tableau de bord*) : l'AJ, les 507 h, la date d'examen.
3. **Anticipez** (page *Réexamen*) : la projection vous dit à partir de quand votre droit ne serait
   plus garanti, et ce qu'il faudrait signer pour le préserver.

Au quotidien : la page **Actions** garde votre liste de tâches, et **⌘K** (ou `Ctrl+K`) ouvre une
recherche qui répond à vos questions — « combien je touche », « quand mon droit expire », « que dois-je
déclarer ».

## Documentation

| Document | Contenu |
|---|---|
| [Mode d'emploi](docs/MODE-EMPLOI.md) | Les écrans, la saisie, la lecture des résultats |
| [Anticipation du réexamen](docs/ANTICIPATION.md) | Comment fonctionne la projection, les scénarios, les recommandations |
| [Fiscalité](docs/FISCALITE.md) | Les quatre modules, les règles appliquées, les points de vigilance |
| [Résumés juridiques](docs/RESUMES-JURIDIQUES.md) | Le tableau des règles des annexes 8 et 10, ligne par ligne |
| [Sources](docs/SOURCES.md) | Toutes les sources officielles, avec la date de vérification |
| [Développement](docs/DEVELOPPEMENT.md) | Stack, structure, tests, comment contribuer |
| [Publication](docs/PUBLICATION.md) | GitHub Pages, versions, workflows, protection de `main` |
| [Description du dépôt](docs/DESCRIPTION-DEPOT.md) | Description, topics et réglages de l'interface GitHub |

## Licence et origine

MIT — voir [LICENSE](LICENSE).

Ce projet s'inspire de
**[SImulateurIntermittece](https://github.com/mysteropodes/SImulateurIntermittece)** de
[mysteropodes](https://github.com/mysteropodes), publié en CC0 1.0 : nous avons repris son moteur
de calcul et ses tests **sans y toucher**, puis écrit l'interface, l'anticipation, le module
fiscal, le dossier et la marque. Détail dans [docs/SOURCES.md](docs/SOURCES.md#crédits-et-origine).
