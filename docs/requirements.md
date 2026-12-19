# Private poker table MVP

December 8, 2026

Host one private no-limit Texas Hold’em table for 2–10 friends on your website. Display U.S. dollars throughout and calculate bets, payouts and results in integer cents. Each game night is one session, even if it runs past midnight. Use a green-felt table with a layout that works on desktop and mobile.

## Game-night flow

| Step | What the MVP needs |
| --- | --- |
| Create and invite | Host starts a session with a nickname and clicks Invite to copy the private link directly. The app confirms the copy and offers manual copying if the browser blocks clipboard access. Only one session can be live at a time. |
| Take a seat | A friend opens the link, selects an open seat, enters a nickname and requested starting stack, then waits for approval. They can cancel the request. The host sees the requests and can approve or decline them. |
| Start and play | Host starts with at least two funded, active players. The table rotates so each seated player appears at the bottom of their own screen. Everyone sees the board, pot, stacks, bets, dealer button and whose turn it is. Betting follows the actual seat order. Players see their own hole cards and the legal actions for their turn. Use one amount field for bets and raises. |
| Manage the table | Host can pause after the hand, resume or end the session. Players can sit out, return, leave with their stack, or ask for more chips. Seat and chip changes take effect between hands. A refresh or brief disconnect restores the same browser’s seat and hand. |
| See results | A compact panel shows recent hand results and a session ledger. Each player can see their buy-ins, rebuys, top-ups, cash-outs, current stack and net. Expand a player to see timestamped chip transactions and cumulative buy-in and cash-out totals. Ending the session records any remaining stacks as cash-outs and keeps the final ledger available to the group. |

## Host settings

| Setting | Proposed default |
| --- | --- |
| Small and big blind | $0.10 / $0.20, with one blind level. |
| Time per betting decision | 30 seconds by default. The host can set 1–300 seconds in Settings. A change applies from the next hand. |
| Allow live UTG straddle | On. The host can change the big-blind multiplier, which defaults to 2×. One optional straddle when at least three players are active and UTG can cover it. |
| Allow rebuys and top-ups | On. The player chooses the dollar amount. The host approves or declines that exact amount. A rebuy funds a busted stack. A top-up adds to a live stack. |

Prefill the seat form with $20.00. Players can edit the amount to the cent. Highlight the active seat and show its countdown to everyone. Start a new clock for each betting decision. On timeout, check if legal or fold. Use a short delay before automatically dealing the next hand, with the host’s pause control available throughout. Sit-out players skip the next deal.

When straddles are enabled, show the small and big blinds, then highlight the eligible under-the-gun (UTG) player, immediately clockwise from the big blind. Give that player five seconds to straddle or pass before dealing any cards. If they straddle, preflop action starts to their left and they retain the option to raise. If they pass or the timer expires, deal with the two blinds. A pause or end before the deal cancels the offer and the displayed blinds.

## Correctness required for the first game

- Play a full hand from blinds through showdown, or award the pot if everyone else folds. Cover heads-up action order, legal raises, short all-ins, side pots, ties, odd chips and uncalled bet returns.
- Keep the shuffle, legal actions, clock and chip totals on the server. The client receives only public information and that player’s own hidden cards. Reveal eligible cards at showdown or once a contested all-in closes betting. Pending guests can see public table information.
- Keep table and ledger changes in persistent storage. Enforce seat and host permissions on the server. A duplicate action or rebuy approval must apply only once.
- Reuse the same session player record after a same-browser reconnect or rejoin. Compute net as cash-outs + stack − buy-ins between hands, including rebuys and top-ups in buy-ins. While a hand is in progress, label net as of the last settled hand.

## Later additions

Leave built-in chat and voice/video, tournaments, Omaha, run it twice, antes, bomb pots, rabbit hunting, seat shuffling, themes, time banks, keyboard shortcuts, hand replay and CSV export for later.

## Ready for game night

1. Host and friends can join, request seats, receive approvals and finish a heads-up game from separate desktop and mobile browsers.
2. Three or more players can play a hand with a custom straddle amount and a short all-in. Action order, side pots and payouts reconcile.
3. A player can bust, rebuy, sit out and leave. A top-up or rebuy applies once between hands. Refreshing mid-hand restores the seat without exposing anyone else’s cards.
4. The host can pause and resume. The final ledger accounts for every chip and groups a session that crosses midnight. Ending that session frees the single table for the next game night.

## Deployment

See the [self-hosting instructions](../README.md#self-host) for HTTPS and persistent SQLite storage.
