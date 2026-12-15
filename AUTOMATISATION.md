# Contrôle automatique des sites officiels

Chaque lundi, GitHub lance `scripts/verifier.py` : il teste les liens de `data.json`, détecte les pages qui ont changé et repère les dates proches de « date limite », « candidatures », « deadline »… Il ajoute ses résultats dans `data.json` (clés `check` et `sug`) et ouvre un ticket avec un rapport.
**Il ne modifie jamais `dl`, `verified` ni `url`.** C'est toi qui confirmes les dates.

## Installation (une seule fois, depuis le site github.com)
1. Dans ton dépôt : **Add file → Create new file**. Nom : `scripts/verifier.py` (le `/` crée le dossier). Colle le contenu du fichier `scripts/verifier.py` du zip, puis **Commit changes**.
2. Même chose avec le nom `.github/workflows/verifier-sites.yml` et le contenu du fichier du même nom.
3. **Settings → Actions → General → Workflow permissions** : choisis **Read and write permissions**, puis **Save**.
4. Vérifie que **Settings → General → Features → Issues** est coché.
5. Onglet **Actions → Contrôle des sites officiels → Run workflow** pour un premier essai (1 à 2 minutes).

## Détection des dates (sans IA ni coût)
Le contrôle utilise d'abord une extraction locale du texte des pages : aucun service d'IA externe, aucune clé API et aucun quota ne sont nécessaires. Le vocabulaire détecté couvre notamment « candidatures », « déposer », « envoyer », « date butoir », « apply » et « submission ». Une date n’est proposée que si son contexte indique une clôture ou une période d’ouverture des candidatures. Les dates du festival et les étapes après candidature (jury, résultats, fichiers RAW) sont écartées autant que possible. Le script examine aussi les lignes voisines lorsqu’un site coupe une phrase dans son HTML.

Une analyse IA externe peut être activée séparément si tu disposes d'un fournisseur et d'une clé compatibles : définir `LLM: 'on'`, `LLM_API_KEY` et éventuellement `LLM_ENDPOINT` / `MODEL` dans les secrets et variables GitHub. Elle est désactivée par défaut pour éviter les erreurs de quota et les appels payants involontaires. La réponse IA reste soumise à une vérification stricte de la phrase source.

**Important :** les dates trouvées restent des suggestions à valider. Le script ne modifie jamais `dl`, `verified` ni `url`.

## Lire le résultat
- Onglet **Issues** : un ticket « Contrôle des sites du … » liste les liens injoignables, les pages modifiées et les dates trouvées.
- Dans l'app, la carte affiche « Lien à vérifier » ou « Page modifiée », et le volet « Contrôle automatique du site » montre les dates trouvées.

## Confirmer une date
1. Ouvre le site officiel et vérifie la date limite de l'édition à venir.
2. Dans `verifications.json` (fichier séparé, que le contrôle automatique ne touche jamais), ajoute une entrée avec l'identifiant de l'événement (champ `id` dans `data.json`) :
   ```
   "bird-photographer-of-the-year": {"dl": "2026-12-13", "verified": "12 déc. 2026", "niveau": "officielle", "source": "https://www.birdpoty.com/faq"}
   ```
   `niveau` vaut `officielle` (site de l'organisateur) ou `secondaire` (annuaire, presse). `note` (facultatif) ajoute une remarque.
3. Commit : la carte affiche « Date confirmée le 12 déc. 2026 · site officiel » avec un lien vers la source.
4. Une date confirmée n'est valable que pour l'édition vérifiée : l'année suivante, elle repasse automatiquement en « estimée ».

## À savoir
- Facebook, Instagram et les sites qui bloquent les programmes ne sont pas contrôlables : ils sont listés à part.
- Les dates proposées viennent de phrases lues sur la page : elles peuvent être fausses ou concerner une autre édition.
- GitHub désactive les tâches planifiées d'un dépôt public sans aucune activité depuis 60 jours : relance-les depuis l'onglet Actions si besoin.

## Améliorations du contrôle (V3)

- Le contrôle distingue les erreurs HTTP, les erreurs réseau et les certificats TLS expirés/invalides. La vérification HTTPS n'est jamais désactivée.
- Si la page principale ne contient pas de date limite, le script peut consulter jusqu'à quatre liens internes pertinents (candidature, inscription, exposant, règlement, concours, etc.).
- Les phrases coupées entre blocs HTML ne sont recollées que lorsque la coupure ressemble à une échéance incomplète ; les dates de plusieurs étapes dans une même phrase sont traitées séparément.
- Les dates liées à l'âge, aux dates du festival, au jury, aux résultats ou aux fichiers RAW ne sont pas proposées comme clôtures de candidatures lorsqu'elles ne désignent pas le dépôt initial.
- Chaque proposition porte une indication de confiance. Elle reste à confirmer manuellement et aucune date de l'application n'est modifiée.
- Des tests automatiques locaux sont exécutés avant chaque contrôle GitHub Actions (`python -m unittest discover -s tests -v`).

## Espace privé de validation multi-utilisateurs

La version V6 ajoute `admin.html` et une base Supabase optionnelle pour permettre aux membres invités de partager les corrections de dates. Voir `INSTALLATION-ADMIN.md` pour la création du projet, la configuration des comptes et l'import initial. Tant que Supabase n'est pas configuré, l'application publique continue de fonctionner avec ses fichiers JSON locaux.
