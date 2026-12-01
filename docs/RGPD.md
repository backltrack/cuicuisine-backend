# Conformité RGPD — Cuicuisine

Document interne du responsable de traitement (administrateur du serveur).
À tenir à jour quand une donnée, un sous-traitant ou une durée change, en même
temps que la politique de confidentialité affichée dans l'app (textes `privacy_*`
de `lib/l10n/intl_*.arb`).

Dernière mise à jour : 1er décembre 2026.

## 1. Registre des traitements (article 30)

| | |
|---|---|
| **Traitement** | Service de livres de recettes partagés (application Cuicuisine) |
| **Responsable** | Administrateur du serveur. Contact : adresse `GMAIL_ADDRESS` de la configuration, affichée dans l'app via `GET /privacy` |
| **Finalités** | Compte utilisateur, synchronisation multi-appareils, partage de livres / listes de courses / menus, vérification d'email, récupération de mot de passe |
| **Base légale** | Exécution du service demandé (art. 6.1.b) |
| **Personnes concernées** | Utilisateurs inscrits |
| **Données** | Identité : nom, email. Authentification : mot de passe haché (bcrypt), date de changement de mot de passe. Contenu : livres, recettes, photos, commentaires (id + initiales de l'auteur), tags, ingrédients, favoris, listes de courses, menus, rayons, demandes d'accès (nom du demandeur). Cave à vin (facultative) : copie en lecture seule des vins en stock importés depuis l'app PLOC (nom, millésime, couleur, pays/région/appellation, cépages, apogée, température de service, emplacement) ; les fichiers producteurs, achats et dégustations de PLOC ne sont jamais importés (minimisation). Technique : journaux serveur (IP, date, requête) |
| **Destinataires** | Membres des livres / listes / menus partagés par l'utilisateur. Sous-traitant : Google (Gmail, envoi des emails) |
| **Transferts hors UE** | Gmail (États-Unis), encadré par le Data Privacy Framework UE–États-Unis |
| **Hébergement** | Raspberry Pi à domicile, France. Sauvegardes locales (pas d'envoi cloud) |
| **Durées** | Compte et contenu : jusqu'à suppression du compte. Cave à vin : jusqu'au prochain import (remplacement complet), à sa suppression dans l'app ou à celle du compte (pas de purge des comptes inactifs). Journaux : 30 jours (`debugLog.py`, rotation Docker `compose.yaml`). Codes de vérification / récupération : 15 min, purgés au plus tard après 1 h. Sauvegardes : 15 dernières archives (`scripts/backup.sh`). Jeton de session : 90 jours, invalidé au changement de mot de passe |

## 2. Exercice des droits

| Droit | Comment |
|---|---|
| Information (art. 13) | Page « Confidentialité » de l'app : paramètres, compte, écran d'inscription |
| Accès / portabilité (art. 15, 20) | App : Compte → Télécharger mes données (`GET /users/me/export` : zip avec `donnees.json`, cave à vin comprise, + photos) |
| Rectification (art. 16) | Nom : dans l'app. Email : sur demande au contact, à faire en base (`users.email`) |
| Effacement (art. 17) | App : Compte → Supprimer mon compte (`DELETE /users/me/delete`, `mongo.deleteUser`) : livres / listes / menus partagés transmis au plus ancien membre si l'utilisateur en était propriétaire, supprimés s'ils deviennent orphelins ; commentaires anonymisés ; photos des recettes supprimées effacées ; demandes d'accès, cave à vin, codes de vérification et de récupération, journal des changements le concernant purgés |
| Opposition, limitation, autres | Par email au contact ; réponse sous un mois |

Une suppression faite à la main en base doit passer par `mongo.deleteUser(id)` pour
appliquer les mêmes règles. Les sauvegardes existantes ne sont pas modifiées :
la donnée disparaît à leur rotation (15 archives).

## 3. Mesures de sécurité (article 32)

- HTTPS (Caddy, certificat Let's Encrypt).
- Email et mot de passe chiffrés en RSA (OAEP) en plus de HTTPS lors de la connexion et de l'inscription ; clé privée lisible par le seul utilisateur du conteneur (`Dockerfile`).
- Mots de passe hachés bcrypt.
- Jetons JWT : accès 1 h, session 90 jours, refusés s'ils sont antérieurs au dernier changement de mot de passe.
- Vérification de l'email par code avant création du compte (1 code / minute, 5 / heure par adresse).
- Contrôle d'accès serveur sur chaque livre, recette, liste, menu, demande d'accès.
- Pas de contenu de requête, de jeton ni de mot de passe dans les journaux (niveau `INFO` en production).
- Pas de traceur, d'analytics ni de service tiers dans l'app (polices intégrées).
- Données locales de l'app effacées à la déconnexion.

## 4. Violation de données (articles 33-34)

En cas de fuite (vol du serveur, accès non autorisé) : notifier la CNIL sous 72 h
(https://notifications.cnil.fr) si un risque existe pour les personnes, et prévenir
les utilisateurs concernés si le risque est élevé. Changer `SECRET_KEY_ACCESS` /
`SECRET_KEY_REFRESH` invalide toutes les sessions.
