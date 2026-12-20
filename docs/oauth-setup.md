# Connecting your Google account

TagLinc Google Ads MCP uses **your own** Google credentials. Nothing is sent to TagLinc.
Credentials are stored in your operating system's keyring (macOS Keychain, Windows
Credential Manager, Linux Secret Service) and never appear in MCP client config files,
logs or tool output.

You can connect a profile in one of three ways:

| Method | Best for | Command |
|---|---|---|
| OAuth "Desktop app" client (recommended) | Individuals and agencies using their own Google login | `taglinc-google-ads-mcp auth login --client-secrets client_secret.json` |
| Application Default Credentials (ADC) | People who already use `gcloud` | `taglinc-google-ads-mcp auth login --adc` |
| Service account | Servers and automation | `taglinc-google-ads-mcp auth login --service-account key.json` |

## 1. OAuth Desktop client (recommended)

All of this is free and needs no billing account.

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project, or pick
   an existing one.
2. Enable the **Google Ads API** (APIs & Services → Library). Then open the Google Ads API
   page in the console and note the project's **access level** (see below).
3. Configure the **OAuth consent screen** (Google Auth Platform → Branding / Audience):
   - User type: *External* (or *Internal* for Google Workspace organisations).
   - Add yourself as a test user while you set it up.
   - **Publish the app ("In production") before relying on it.** While an app is in
     *Testing* status, Google expires refresh tokens after **7 days**. After publishing, run
     `auth login` again, because tokens issued during Testing keep the 7-day limit. You'll see
     an "unverified app" warning on your own app's consent screen; that's expected for a
     personal client.
4. Create credentials → **OAuth client ID** → application type **Desktop app**. Download the
   JSON file. A "Web application" client won't work, and the CLI will tell you so.
5. Log in:

   ```bash
   taglinc-google-ads-mcp auth login --client-secrets ~/Downloads/client_secret_XXXX.json
   ```

   Your browser opens Google's consent page. The CLI listens on `http://127.0.0.1:<random port>`
   for the redirect and uses PKCE and a `state` check. Leave every requested permission
   ticked.

You can delete the downloaded JSON afterwards; the client ID and secret are kept in your
keyring with the refresh token.

### Permissions (scopes)

| Enabled tool groups (`TAGLINC_GOOGLE_ADS_CAPABILITIES`) | Scope requested |
|---|---|
| any | `https://www.googleapis.com/auth/adwords` |

Google Ads has a single scope for reading **and** changing accounts; there is no read-only
scope. What this server may do is limited by the tool groups you enable, not by the scope.
Enabling write groups later doesn't need a new login. Your Google account also needs access to
the Google Ads account itself (or to a Manager account above it).

### Google Ads API access level (no developer token)

Google retired Google Ads **developer tokens** on 2026-09-09. API access now follows the
**access level of the Google Cloud project** that owns your OAuth client:

| Access level | Reaches | Operations per day |
|---|---|---|
| Test | Test accounts only (granted when you enable the API) | 15,000 |
| Explorer | Test and production accounts (no account creation, user management, keyword planning or billing) | 2,880 on production accounts, 15,000 on test accounts |
| Basic | Test and production accounts; needs brand verification | 15,000 |
| Standard | Test and production accounts; manual review | Unlimited |

With **Test** access, calls to real accounts fail with an authorization error. Apply for a
higher level from the Google Ads API page of your Cloud project. These limits are set by
Google and can change; see Google's
[access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels)
page. A developer token in your environment is ignored, and `doctor` says so.

### Manager (MCC) accounts

If you reach client accounts through a Manager account, set
`TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` to the Manager's 10-digit ID (or pass
`login_customer_id` to a tool). It is sent as the `login-customer-id` header.

### Test accounts (for trying write tools)

To try changes without touching real campaigns, use a Google Ads **test account**: it can't
serve ads, so nothing is spent. Google's rules
([test accounts](https://developers.google.com/google-ads/api/docs/best-practices/test-accounts)):

1. Sign in with a Google account that is **not** linked to a production Manager account and
   create a test Manager at <https://ads.google.com/nav/selectaccount?sf=mt> (it shows a red
   "Test account" label).
2. In the test Manager, create a client account (Accounts → + → Create new account). Every
   client under a test Manager is a test account.
3. If your OAuth consent screen is in "Testing", add that Google account under **Test users**.
4. Log in as a separate profile, so your normal credential stays as it is:

   ```bash
   taglinc-google-ads-mcp --profile adstest auth login --client-secrets client_secret.json
   ```

5. Use the test Manager as `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` and the test client as the
   default customer. `doctor --online` should say "test account". A production Manager can't
   manage test accounts.

## 2. Application Default Credentials

```bash
gcloud auth application-default login \
  --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/cloud-platform
taglinc-google-ads-mcp auth login --adc
```

Only a marker is stored; credentials stay where `gcloud` keeps them. To revoke, run
`gcloud auth application-default revoke`.

## 3. Service account

1. Create a service account in Google Cloud and download a JSON key. Keep it private:
   `chmod 600 key.json`.
2. In Google Ads → Admin → Access and security, add the service account's email as a user
   of the account (Read only, or Standard if you enable write groups).
3. Run `taglinc-google-ads-mcp auth login --service-account /path/to/key.json`.

Only the key file's path and email are stored. If you move the key file, log in again.

## Multiple accounts (profiles)

Every command accepts `--profile NAME`. MCP clients pick a profile with the
`TAGLINC_GOOGLE_ADS_PROFILE` environment variable in their server config.

```bash
taglinc-google-ads-mcp --profile client-a auth login --client-secrets client_secret.json
taglinc-google-ads-mcp auth list
```

## Checking and removing access

```bash
taglinc-google-ads-mcp auth status --online   # refreshes once against Google
taglinc-google-ads-mcp doctor --online
taglinc-google-ads-mcp auth logout            # delete from this machine only
taglinc-google-ads-mcp auth revoke            # revoke at Google, then delete locally (asks first)
```

You can also remove access at any time at <https://myaccount.google.com/permissions>.

## Machines without a keyring

Headless Linux servers often have no Secret Service. There you can opt in to an owner-only
file store:

```bash
export TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE=file
```

Credentials are then written to `<config dir>/credentials/<profile>.json` with mode `0600`,
inside a `0700` directory. Anyone with access to your user account can read them, so prefer the
keyring wherever one is available. On Windows, file permissions aren't restricted by this
tool. Use the keyring (Credential Manager) there.

The config directory defaults to your platform's user config folder. Override it with
`TAGLINC_GOOGLE_ADS_CONFIG_DIR`.
