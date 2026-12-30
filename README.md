# Uber, a Grana Bot app

Requests rides from the chat: shows the price on a card, calls the car only with the person's tap and follows it to the end.
This is not an official Uber path: it may stop working, and Uber may restrict the account.

This repository is a Hermes plugin. Grana Bot copies it, unchanged, to `plugins/app-uber/` on the user's machine.

## Layout
- `plugin.yaml`, `__init__.py`, `skills/` and the code: the plugin. `version` lives only in `plugin.yaml`.
- `grana_app/`: what is specific to Grana Bot. `app.json` (manifest), `icon.svg` and `pages/` (shown in the menu).
- `tests/`

Structure and code are in English; everything the person reads, and the skills, are in Portuguese.
The person's data never lives here: it goes to `app-data/uber/` (answers in `config.json`) and `exportar/apps/uber/`.

## Releasing
1. Bump `version` in `plugin.yaml`.
2. Green tests, commit on `main`.
3. In `grana-bot`, change this app's `commit` in `catalogo.json`. That fixed commit is what reaches users.

Who can see the app is also set there (`so_para`). No secrets and no personal data in this repository.

## Tests
    python3 tests/test_uber.py                                    # no network, with a fake Uber
    GRANA_BOT=<grana-bot folder> python3 tests/test_routes.py     # end to end with the router

No test calls a real car.
