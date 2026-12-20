# Troubleshooting

Start with:

```bash
taglinc-google-ads-mcp doctor --online
```

`doctor --online` refreshes your login, lists the Google Ads accounts this Google account can
open, checks `TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID`, and reads the default account's currency,
time zone and whether it is a **test** or **production** account. Errors from Google Ads come
with their code (for example `authorizationError.USER_PERMISSION_DENIED`) and a request ID you
can quote to Google support.

## `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` (or `DEVELOPER_TOKEN_NOT_APPROVED`)

Your Google Cloud project has **Test** access, which only reaches Google Ads *test* accounts.
Apply for Explorer (or Basic/Standard) on the Google Ads API page of your Cloud project. No
developer token is involved any more: Google retired them on 2026-09-09.

## `AUTHORIZATION_ERROR` right after an upgrade

Google has reported that projects whose access level was raised after 2026-09-09 can still be
refused on production accounts for a while, while test accounts work. Wait and retry. Also
check that the OAuth client you logged in with belongs to the project that was upgraded.

## `USER_PERMISSION_DENIED` or `INVALID_LOGIN_CUSTOMER_ID_SERVING_CUSTOMER_ID_COMBINATION`

You reach this account through a Manager (MCC) account. Set
`TAGLINC_GOOGLE_ADS_LOGIN_CUSTOMER_ID` to that Manager's 10-digit ID (or pass
`login_customer_id`), and make sure the Manager really manages the account.

## `NOT_ADS_USER`

The Google account you logged in with has no Google Ads access. Run `auth login` again and
choose an account that can open Google Ads.

## `MISSING_TOS`

Accept the Google Ads API terms for your Cloud project at
<https://console.cloud.google.com/google/ads-apis/overview>.

## "invalid_grant" / access stops working after about a week

Your OAuth consent screen is probably still in **Testing** status. Google expires refresh tokens
from such apps after 7 days. Publish the app ("In production") in Google Cloud Console, wait a
few minutes, then run `taglinc-google-ads-mcp auth login` again. The same error appears if you revoked
access at <https://myaccount.google.com/permissions> or changed your password.

If the **Publish app** button is disabled for your project, use
[Application Default Credentials](oauth-setup.md#2-application-default-credentials) or a
[service account](oauth-setup.md#3-service-account) instead.

## "This is a 'Web application' OAuth client"

Create a new OAuth client of type **Desktop app** and use its JSON file. Web clients don't
allow the local loopback redirect this tool uses.

## "Some permissions were not granted"

Google lets you untick individual permissions on the consent page. Run `auth login` again and
leave everything ticked.

## "The OS keyring is unavailable"

On Linux, install and unlock a Secret Service provider (GNOME Keyring or KWallet). On a
headless server, opt in to the file store (`TAGLINC_GOOGLE_ADS_CREDENTIAL_STORE=file`); see
[oauth-setup.md](oauth-setup.md#machines-without-a-keyring).

## Sign-in page doesn't open / "Google sign-in did not complete"

- Use `--no-browser` and open the printed URL yourself. The browser must run on the **same
  machine**, because Google redirects to `127.0.0.1`.
- Sign-in times out after 5 minutes. Run the command again.
- A firewall that blocks connections to `127.0.0.1` will also break the redirect.

## macOS asks whether Python may access the local network

When no Application Default Credentials are configured, Google's auth library checks whether
it's running on Google Cloud by contacting the cloud metadata address. macOS may ask whether
to allow Python to find devices on your local network. TagLinc Google Ads MCP works the same whichever
you choose.

## Service account: "Service account key file is missing"

The key file was moved or deleted after login. Put it back, or log in again with its new path.
