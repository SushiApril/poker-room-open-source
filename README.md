# Poker Room

A private, single-table no-limit Hold’em web app. Players join through a session link. The host approves seat requests and requested amounts. The default buy-in is $20.00 and the blinds are $0.10/$0.20. The host can configure the blinds and the live UTG straddle multiplier, which defaults to 2× the big blind. The table and ledger display U.S. dollars, with all game arithmetic in integer cents.

## Run locally

Use Python 3.11 or newer. From this directory:

```sh
POKER_HOST_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export POKER_HOST_KEY
printf 'Local host key: %s\n' "$POKER_HOST_KEY"
BASE_PATH=/poker python3 server.py
```

Open [the local table](http://127.0.0.1:8766/poker/). Enter the host key to create a session. Click **Invite** to copy the invitation and open it in a separate browser profile to join as a friend. Local state lives in `data/poker.sqlite3` by default.

Your own seat appears at the bottom of your screen. The active seat shows its countdown to everyone. The host can change the default 30 seconds per betting decision in **Settings**. Changes take effect on the next hand. With straddles enabled, the table shows the two blinds and gives the player immediately clockwise from the big blind five seconds to straddle before the cards are dealt.

## Tests

```sh
python3 -m unittest discover -v
node --test test_frontend.cjs
```

The suites cover hand ranking, betting and blinds, all-ins, side pots and ties, timed turns, seat and ledger changes, and the five-player flow through HTTP and SQLite. Seeded simulations check payouts, chip conservation, and deck integrity. Cash-game betting and split-pot expectations follow [Robert’s Rules of Poker](https://www.pagat.com/docs/RobsPkrRules11.pdf) and [Poker TDA rules](https://www.pokertda.com/view-poker-tda-rules/).

Run the exhaustive check of all 2,598,960 five-card deals with:

```sh
POKER_EXHAUSTIVE_RANKS=1 python3 -m unittest -v test_hand_rankings
```

## Sound credits

Card dealing, folding, bets, and payouts use Kenney’s [Casino Audio](https://kenney.nl/assets/casino-audio). The check tap and turn bell use Kenney’s [Impact Sounds](https://kenney.nl/assets/impact-sounds). Both packs are CC0. The clips were trimmed and level-matched for the table.

## Self-host

Run one instance with persistent storage for SQLite. If you use a reverse proxy, route `/poker` and `/poker/*` to the app.

```caddy
@poker path /poker /poker/*
reverse_proxy @poker 127.0.0.1:8766
```

For a Docker deployment on the same host as the reverse proxy:

```sh
docker build -t private-poker .
docker run --name private-poker --restart unless-stopped \
  -p 127.0.0.1:8766:8766 \
  -e POKER_HOST_KEY \
  -e PUBLIC_ORIGIN=https://poker.example.com \
  -v private-poker-data:/data private-poker
```

Set a fresh random `POKER_HOST_KEY` in the host’s environment before running the container. Set `PUBLIC_ORIGIN` to the origin your players will use. Use HTTPS at the reverse proxy. If the site's routing is managed elsewhere, configure the equivalent path mapping there. The app uses same-origin HTTP requests for live updates and stores completed sessions on the mounted volume. Avoid logging query strings on the poker route because they may contain invitation links.

## License

The code is available under the [MIT License](LICENSE). The bundled sounds are CC0, as described in [Sound credits](#sound-credits).
