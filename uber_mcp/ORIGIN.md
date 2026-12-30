# Where this code comes from

Copy of <https://github.com/benjamin-di/uber-mcp-server> (MIT, notice in `LICENSE`), pinned at commit
`7e1c8d20ea5e23eb1fdc6b7d7a20180e1072ebf2` (version 0.13.2). Do not update without reading the diff: this code talks to
Uber's rider site with a person's session.

Left out: `server.py` (FastMCP), `cli.py`, `login/*`, `auth.py`, `accounts.py`, `web_identity.py`, `connect*.py`,
`identity.py`, `logs.py` and the tests. The MCP server and the project's login are not used: `uber_app.py` calls the library
directly and signs in through the person's browser (`uber_login.mjs`).

Changes from the original:

- `account.py`: the `unlisted` hook (a selected payment method Uber does not list, e.g. NuPay).
- `booking.py`, cancelling: compares the approved fee, not the notice text, which changes when the driver shows up.
- `booking.py`, requesting: `price_slack` accepts a small rise of a fixed price after the tap (0 in the library; the app uses
  R$ 1). The caps apply to the new price.
