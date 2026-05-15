# Ajout du domaine personnalisé `transcription.nxtfood.fr`

---

## Étape 1 — Vérifier la propriété du domaine dans Google Search Console

GCP exige de prouver que tu possèdes `nxtfood.fr` avant d'autoriser tout domain mapping.

1. Va sur **https://search.google.com/search-console**
2. Connecte-toi avec le compte Google lié au projet GCP `stt-reunion`
3. Clique **Ajouter une propriété** (bouton en haut à gauche)
4. Choisis **Domaine** (pas "Préfixe d'URL") et entre :
   ```
   nxtfood.fr
   ```
5. Clique **Continuer**
6. Google affiche un enregistrement DNS TXT du type :
   ```
   google-site-verification=XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX
   ```
7. **Copie cette valeur** — tu en as besoin à l'étape suivante

---

## Étape 2 — Ajouter l'enregistrement TXT de vérification chez le registrar

Dans l'interface de gestion DNS de `nxtfood.fr` (OVH, Gandi, Cloudflare…) :

1. Connecte-toi à ton espace client
2. Va dans la gestion de la zone DNS de `nxtfood.fr`
3. Ajoute un nouvel enregistrement :
   - **Type** : `TXT`
   - **Nom / Sous-domaine** : `@` (ou laisser vide selon le registrar — représente la racine `nxtfood.fr`)
   - **Valeur** : colle la valeur copiée à l'étape 1
   - **TTL** : `3600` (ou la valeur par défaut)
4. Sauvegarde

Attends 5 à 10 minutes que l'enregistrement se propage, puis vérifie :

```bash
dig nxtfood.fr TXT
```

La valeur `google-site-verification=XXX` doit apparaître dans la réponse.

---

## Étape 3 — Valider la vérification dans Search Console

1. Retourne sur **https://search.google.com/search-console**
2. Sur la propriété `nxtfood.fr`, clique **Vérifier**
3. Si la propagation DNS est faite, tu vois **"Propriété vérifiée"**

> En cas d'échec, attends encore 10 minutes et réessaie. Le TXT peut mettre jusqu'à 48h à se propager, mais en pratique c'est rapide.

---

## Étape 4 — Créer le domain mapping sur Cloud Run

```bash
gcloud run domain-mappings create \
  --service nxtfood-stt-app \
  --domain transcription.nxtfood.fr \
  --region europe-west1 \
  --project stt-reunion
```

La commande affiche les enregistrements DNS à ajouter dans ta zone. Note la valeur retournée, par exemple :

```
NAME                        TYPE   DATA
transcription.nxtfood.fr.   CNAME  ghs.googlehosted.com.
```

Si la commande échoue avec une erreur de propriété de domaine, retourne à l'étape 3.

Vérifie que le mapping a bien été créé :

```bash
gcloud run domain-mappings list \
  --region europe-west1 \
  --project stt-reunion
```

Tu dois voir `transcription.nxtfood.fr` dans la liste avec le statut `UNKNOWN` ou `PENDING` (normal à ce stade).

---

## Étape 5 — Ajouter l'enregistrement CNAME chez le registrar

Retourne dans la gestion de la zone DNS de `nxtfood.fr` chez ton registrar.

Ajoute un nouvel enregistrement :

| Type  | Nom             | Valeur                  | TTL  |
|-------|-----------------|-------------------------|------|
| CNAME | `transcription` | `ghs.googlehosted.com.` | 3600 |

> Le nom `transcription` (sans le `.nxtfood.fr`) représente le sous-domaine.
> Certains registrars demandent le nom complet : `transcription.nxtfood.fr.` avec un point final.

Sauvegarde.

---

## Étape 6 — Vérifier la propagation DNS du CNAME

Attends quelques minutes puis vérifie :

```bash
dig transcription.nxtfood.fr CNAME
```

La réponse doit contenir :
```
transcription.nxtfood.fr.   3600   IN   CNAME   ghs.googlehosted.com.
```

Tant que cette ligne n'apparaît pas, le certificat TLS ne peut pas être émis.

---

## Étape 7 — Attendre le certificat TLS

GCP provisionne automatiquement un certificat Let's Encrypt une fois le CNAME propagé. Surveille le statut :

```bash
gcloud run domain-mappings describe \
  --domain transcription.nxtfood.fr \
  --region europe-west1 \
  --project stt-reunion
```

Dans le champ `status.conditions`, attends que toutes les conditions soient `True` :

```yaml
- lastTransitionTime: "..."
  status: "True"
  type: Ready
```

Relance la commande toutes les 5 minutes. Le provisionnement prend **10 à 30 minutes** après la propagation DNS.

---

## Étape 8 — Ajouter l'URI de redirection dans Azure AD

L'authentification Microsoft doit connaître la nouvelle URL de callback.

1. Va sur **https://portal.azure.com**
2. Dans la barre de recherche en haut, tape **"Inscriptions d'applications"** et clique sur le résultat
3. Dans la liste, clique sur l'app **NxtFood STT**
4. Dans le menu de gauche, clique sur **Authentification**
5. Dans la section **URI de redirection**, clique sur **Ajouter un URI**
6. Entre :
   ```
   https://transcription.nxtfood.fr/oauth2/callback
   ```
7. Clique **Enregistrer** en haut de la page

---

## Étape 9 — Vérifier que tout fonctionne

Ouvre **https://transcription.nxtfood.fr** dans un navigateur en navigation privée.

Ce que tu dois voir dans l'ordre :
1. Redirection automatique vers la page de login Microsoft
2. Connexion avec un compte `@nxtfood.fr`
3. Redirection vers l'app avec la page de transcription
4. Le sélecteur de réunions doit charger les événements du calendrier

Si l'étape 3 échoue avec une erreur Microsoft (`AADSTS50011` ou `redirect_uri mismatch`) → retourne à l'étape 8 et vérifie que l'URI a bien été sauvegardée.

---

## Récapitulatif des actions par interlocuteur

| # | Action | Où | Qui |
|---|--------|----|-----|
| 1 | Vérifier la propriété du domaine | Google Search Console | Admin GCP |
| 2 | Ajouter l'enregistrement TXT | Registrar DNS | Admin DNS |
| 3 | Valider dans Search Console | Google Search Console | Admin GCP |
| 4 | Créer le domain mapping | Terminal (`gcloud`) | Admin GCP |
| 5 | Ajouter l'enregistrement CNAME | Registrar DNS | Admin DNS |
| 6–7 | Attendre propagation + TLS | — | Automatique |
| 8 | Ajouter l'URI de redirection | Portail Azure | Admin Microsoft Entra |

---

## Commandes utiles

```bash
# Vérifier la propagation de l'enregistrement TXT
dig nxtfood.fr TXT

# Vérifier la propagation du CNAME
dig transcription.nxtfood.fr CNAME

# Statut du domain mapping et du certificat TLS
gcloud run domain-mappings describe \
  --domain transcription.nxtfood.fr \
  --region europe-west1 \
  --project stt-reunion

# Lister tous les domain mappings
gcloud run domain-mappings list \
  --region europe-west1 \
  --project stt-reunion

# Logs Cloud Run en temps réel (utile si l'auth échoue)
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-app" \
  --project=stt-reunion --limit=20 --format="value(textPayload)" --freshness=5m
```
