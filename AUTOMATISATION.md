# Contrôle automatique des sites officiels

Chaque lundi, GitHub lance `scripts/verifier.py` : il teste les liens de `data.json`, détecte les pages qui ont changé et repère les dates proches de « date limite », « candidatures », « deadline »…

Le contrôle produit trois éléments :
- `data.json` : uniquement les métadonnées de contrôle (`check`, `sug`, `event_sug`) ;
- `rapport.md` : le rapport lisible ;
- `propositions-dates.json` : un export structuré des dates candidates, des extraits de preuve et des liens à vérifier. Il est conservé comme artefact GitHub pendant 90 jours.

**Aucune date n'est publiée automatiquement : `dl`, `when`, `verified` et `verifications.json` ne sont jamais modifiés par le contrôle.**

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

## Confirmer et publier une date
1. Dans GitHub, ouvre l'exécution du contrôle dans **Actions**, puis télécharge l'artefact `controle-dates-…`.
2. Ouvre `propositions-dates.json` et vérifie chaque extrait sur la page officielle. Les dates de festival (`festival_date_candidates`) ne sont jamais des dates limites de candidature (`deadline_candidates`).
3. Si la date est confirmée, ajoute/modifie l'entrée correspondante dans `verifications.json` (fichier séparé, que le contrôle automatique ne touche jamais) avec l'identifiant de l'événement (champ `id` dans `data.json`) :
   ```json
   "bird-photographer-of-the-year": {"dl": "2026-12-13", "verified": "12 déc. 2026", "niveau": "officielle", "source": "https://www.birdpoty.com/faq"}
   ```
   `niveau` vaut `officielle` (site de l'organisateur) ou `secondaire` (annuaire, presse). `note` (facultatif) ajoute une remarque.
4. Commit : la date confirmée est intégrée à la version GitHub de l'application.
5. Pour Supabase, utilise ensuite l'espace admin de l'application pour appliquer la même correction et vérifie son affichage public. Le workflow n'accède pas à Supabase.
6. Une date confirmée n'est valable que pour l'édition vérifiée : l'année suivante, elle repasse automatiquement en « estimée ».

## À savoir
- Facebook, Instagram, les liens HTTP sans HTTPS et les sites qui bloquent les programmes ne sont pas contrôlables automatiquement : ils sont listés à part. Aucun accès bloqué n’est contourné.
- Les dates proposées viennent de phrases lues sur la page : elles peuvent être fausses ou concerner une autre édition.
- GitHub désactive les tâches planifiées d'un dépôt public sans aucune activité depuis 60 jours : relance-les depuis l'onglet Actions si besoin.

## Améliorations du contrôle (V3)

- Le contrôle sépare désormais les dates de manifestation des dates limites de candidature : elles sont enregistrées dans `event_sug` et `sug` respectivement. Aucune date ne remplace automatiquement `when` ou `dl`.

La sécurité réseau impose HTTPS, la validation normale des certificats TLS, le port public standard et le refus des hôtes locaux/privés. Les redirections sont revérifiées et les liens HTTP sont signalés comme non contrôlables ; aucun contournement TLS n’est autorisé.

Le contrôle distingue les erreurs HTTP, les erreurs réseau et les certificats TLS expirés/invalides. La vérification HTTPS n'est jamais désactivée.
- Si la page principale ne contient pas de date limite, le script peut consulter jusqu'à quatre liens internes pertinents (candidature, inscription, exposant, règlement, concours, etc.).
- Les phrases coupées entre blocs HTML ne sont recollées que lorsque la coupure ressemble à une échéance incomplète ; les dates de plusieurs étapes dans une même phrase sont traitées séparément.
- Les dates liées à l'âge, aux dates du festival, au jury, aux résultats ou aux fichiers RAW ne sont pas proposées comme clôtures de candidatures lorsqu'elles ne désignent pas le dépôt initial.
- Chaque proposition porte une indication de confiance. Elle reste à confirmer manuellement et aucune date de l'application n'est modifiée.
- Des tests automatiques locaux sont exécutés avant chaque contrôle GitHub Actions (`python -m unittest discover -s tests -v`).

## Espace privé de validation multi-utilisateurs

La version V6 ajoute `admin.html` et une base Supabase optionnelle pour permettre aux membres invités de partager les corrections de dates. Voir `INSTALLATION-ADMIN.md` pour la création du projet, la configuration des comptes et l'import initial. Tant que Supabase n'est pas configuré, l'application publique continue de fonctionner avec ses fichiers JSON locaux.


## Publication Supabase
Le workflow GitHub ne possède aucune clé Supabase et ne modifie jamais la base. Après validation, utilise l'espace admin de l'application pour modifier l'événement concerné, puis vérifie son affichage public. Ne place jamais une clé `service_role` dans GitHub Pages ou dans le dépôt. La publication Supabase reste donc une action manuelle volontaire.


## Publication Supabase
Le workflow GitHub ne possède aucune clé Supabase et ne modifie jamais la base. Après validation, utilise l'espace admin de l'application pour modifier l'événement concerné, puis vérifie son affichage public. Ne place jamais une clé `service_role` dans GitHub Pages ou dans le dépôt. La publication Supabase reste une action manuelle volontaire.
