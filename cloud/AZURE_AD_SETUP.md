# Création de l'app Azure AD pour NxtFood STT

Guide pas à pas pour créer une app Azure AD dédiée à l'authentification Microsoft
de l'application de transcription.

---

## Étape 1 — Créer l'app dans Azure AD

1. Va sur **https://portal.azure.com**
2. **Microsoft Entra ID** → **Inscriptions d'applications** → **Nouvelle inscription**
3. Remplis :
   - **Nom** : `NxtFood STT`
   - **Types de comptes pris en charge** : *Comptes dans cet annuaire organisationnel uniquement*
   - **URI de redirection** : `Web` → `https://nxtfood-stt-app-444281673855.europe-west1.run.app/oauth2/callback`
4. Clique **Inscrire**

---

## Étape 2 — Relever les identifiants

Sur la page de l'app nouvellement créée, note :

- **ID d'application (client)** → `CLIENT_ID`
- **ID de l'annuaire (locataire)** → `TENANT_ID` (doit être `21aa992f-60cb-4048-b8b9-64e1fb98e11f`)

---

## Étape 3 — Créer un secret client

1. Menu **Certificats et secrets** → **Nouveau secret client**
2. Description : `stt-oauth2-proxy`
3. Expiration : `24 mois`
4. Clique **Ajouter**
5. **Copie immédiatement la valeur** (elle n'est visible qu'une seule fois)

---

## Étape 4 — Ajouter les permissions API

1. Menu **Autorisations API** → **Ajouter une autorisation**
2. **Microsoft Graph** → **Autorisations déléguées**
3. Ajoute ces deux permissions :
   - `User.Read` *(déjà présente par défaut)*
   - `Calendars.Read`
4. Clique **Accorder le consentement administrateur pour NxtFood** → **Oui**

Le statut doit passer au vert ✓ pour les deux permissions.

---

## Étape 5 — Mettre à jour les secrets GCP

Remplace les valeurs ci-dessous par celles notées à l'étape 2 et 3.

```bash
# Nouveau CLIENT_SECRET (valeur copiée à l'étape 3)
echo -n "NOUVEAU_CLIENT_SECRET" | \
  gcloud secrets versions add oauth2-client-secret --data-file=- --project=stt-reunion
```

---

## Étape 6 — Mettre à jour cloudrun-service.yaml

Dans `cloud/cloudrun-service.yaml`, remplace le `CLIENT_ID` :

```yaml
- name: OAUTH2_PROXY_CLIENT_ID
  value: "NOUVEAU_CLIENT_ID"   # ← remplacer par l'ID de l'étape 2
```

Et met à jour la version du secret client (incrémente le numéro de version) :

```yaml
- name: OAUTH2_PROXY_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: oauth2-client-secret
      key: "NOUVELLE_VERSION"  # ← vérifier avec la commande ci-dessous
```

```bash
# Vérifier le numéro de la dernière version
gcloud secrets versions list oauth2-client-secret --project=stt-reunion
```

---

## Étape 7 — Redéployer

```bash
bash cloud/deploy.sh cloudrun
```

---

## Étape 8 — Vérifier

Ouvre l'URL de l'app :
```
https://nxtfood-stt-app-444281673855.europe-west1.run.app
```

Tu dois voir la page de login Microsoft avec le nom **NxtFood STT**.
Connecte-toi avec un compte `@nxtfood.fr` → l'app doit s'afficher avec le sélecteur de réunions.

---

## Résumé des commandes GCP utiles

```bash
# Lister les versions d'un secret
gcloud secrets versions list oauth2-client-secret --project=stt-reunion
gcloud secrets versions list oauth2-cookie-secret --project=stt-reunion

# Vérifier la valeur d'un secret (ne pas partager la sortie)
gcloud secrets versions access latest --secret=oauth2-client-secret --project=stt-reunion

# Logs Cloud Run en temps réel
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=nxtfood-stt-app" \
  --project=stt-reunion --limit=20 --format="value(textPayload)" --freshness=5m

# Lister les révisions
gcloud run revisions list --service=nxtfood-stt-app --region=europe-west1 --project=stt-reunion
```
