# Mise en place de l’espace privé de validation

## Ce qui est livré

- `admin.html` : connexion par e-mail/mot de passe, tableau partagé, modification de date/statut, historique, import initial et suppression réservée aux administrateurs des festivals et concours.
- `supabase-schema.sql` : tables, rôles, journal de modifications et règles de sécurité (RLS).
- `supabase-config.example.js` : modèle de configuration.
- `index.html` : lien vers l’espace privé et lecture des dates partagées lorsqu’un membre est connecté.

L’application publique continue de fonctionner avec `data.json` si Supabase n’est pas encore configuré. L’espace partagé ne sera opérationnel qu’après les étapes ci-dessous.

## Étape 1 — Créer le projet Supabase

1. Créez un projet sur https://supabase.com/ avec un compte que vous contrôlez.
2. Dans **Project Settings → API**, récupérez le **Project URL** et la clé **anon/public**.
3. Dans **Authentication → Providers → Email**, activez l’authentification par e-mail.
4. Désactivez les inscriptions publiques (**Allow new users to sign up**). Les comptes doivent être invités par l’administrateur.
5. Dans **Authentication → URL Configuration**, ajoutez l’URL de votre application dans les URL autorisées et définissez la redirection vers `admin.html`.

## Étape 2 — Créer ou mettre à jour les tables et règles

Dans **SQL Editor**, exécutez le contenu complet de `supabase-schema.sql`. Si le projet Supabase a déjà été configuré avec une version antérieure, réexécutez également ce fichier : il ajoute la trace des suppressions et la règle qui réserve le droit de suppression aux administrateurs.

## Étape 3 — Configurer le site

Copiez `supabase-config.example.js` vers `supabase-config.js`, puis remplacez les deux valeurs par votre Project URL et votre clé anon/public. La clé `service_role` ne doit JAMAIS être placée dans le site.

## Étape 4 — Créer le premier administrateur

1. Dans Supabase **Authentication → Users**, invitez votre propre adresse e-mail.
2. La personne accepte l’invitation et définit son mot de passe.
3. Dans SQL Editor, exécutez cette requête en remplaçant l’adresse :

```sql
insert into public.member_roles(user_id,email,role)
select id,email,'admin' from auth.users
where lower(email)=lower('VOTRE-ADRESSE@EXEMPLE.FR')
on conflict(user_id) do update set email=excluded.email,role='admin';
```

## Étape 5 — Ajouter les collaborateurs

Invitez chaque personne dans **Authentication → Users**, puis ajoutez son rôle dans SQL Editor :

```sql
-- Collaborateur : peut modifier les dates
insert into public.member_roles(user_id,email,role)
select id,email,'editor' from auth.users
where lower(email)=lower('COLLABORATEUR@EXEMPLE.FR');

-- Consultation seule : remplacez editor par viewer
```

Rôles : `admin` (administration), `editor` (modification), `viewer` (lecture seule). Ne partagez jamais un compte entre plusieurs personnes.

## Étape 6 — Première synchronisation

1. Déployez tous les fichiers du dossier `app` sur le même hébergement, y compris `admin.html`, `supabase-config.js` et `supabase-schema.sql` (le SQL peut aussi rester dans vos archives).
2. Ouvrez `admin.html`, connectez-vous avec le compte administrateur.
3. Cliquez sur **Importer les événements de l’application**. Cette opération ajoute/actualise les fiches sans supprimer d’événement et sans écraser une date déjà présente dans la base.
4. Les collaborateurs peuvent ensuite se connecter à `admin.html`, corriger les dates et choisir leur niveau de fiabilité.
5. Après connexion, `index.html` peut lire les dates partagées sur le même navigateur.
6. Pour GitHub Pages, envoyez les fichiers mis à jour du dossier `app` dans le dépôt GitHub publié par Pages. Vérifiez que `admin.html` et `supabase-config.js` sont publiés à côté de `index.html`, à la même racine.

## Règles de conservation

- Le bouton « Supprimer » apparaît uniquement pour un compte ayant le rôle `admin`, et uniquement sur les festivals et concours (pas sur les expositions).
- La suppression demande de saisir `SUPPRIMER` et reste définitive.
- Une trace de la suppression (nom, date, statut, auteur et horodatage) est conservée dans `event_history`.
- La suppression est également inscrite dans une liste de blocage : l’événement disparaît de la liste publique GitHub Pages et ne revient pas lors d’un nouvel import automatique. Aucun autre événement n’est touché.
- La règle de sécurité Supabase interdit aussi la suppression aux collaborateurs et aux comptes en consultation, même s’ils tentent d’appeler directement l’API.
- Les événements dont la date est inconnue sont importés avec `deadline = NULL` et restent dans la liste.
- Une date ne devient « validée » que lorsqu’un membre autorisé choisit explicitement ce statut.
- Chaque changement de date ou de statut est ajouté à `event_history`.

## Déploiement sur GitHub Pages

GitHub Pages héberge les fichiers statiques ; l’authentification, les rôles et les données partagées sont gérés par Supabase. Ne publiez jamais de clé `service_role` dans le dépôt. La clé `anon/public` est prévue pour le navigateur et doit toujours être protégée par les règles RLS du fichier SQL.

## Limite à connaître

Cette version prépare le système et le code, mais ne crée pas le projet Supabase et ne déploie pas le site à votre place. Il faut réaliser les étapes 1 à 6 avec votre compte d’hébergement. Le partage des dates entre tous les visiteurs anonymes de l’application publique n’est pas activé : la lecture synchronisée est réservée aux membres connectés. La liste publique conserve son fonctionnement actuel.
