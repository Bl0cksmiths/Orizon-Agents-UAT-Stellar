# Sprint 2 Week 2 evidence — escrow v3, channel accounts and merit-based selection

User acceptance for Sprint 2 Week 2: tickets S2-20 to S2-25. Each criterion is a ticket's "Acceptance" line, as corrected by the Week 2 reviews. Everything here is on **testnet**, against the deployed backend, the three product repos' `main`, and the offline unit suites in `unit/`. The raw captures (with `SHA256SUMS`) are in the frontend repo: [`Sprint-2-Evidence/week-2/`](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/tree/main/Sprint-2-Evidence/week-2), added by FE #153.

Status key: **Pass** · **Not yet** (needs a live step that hasn't happened) · **Not checkable** (needs database access).

## 1 · State checked (2026-12-26)

| Layer | Value |
| --- | --- |
| Backend live | `cb36362d` (Week 1 plus S2-22 to S2-25) with `ADMISSION_ENABLED`, `CHAIN_INGEST_ENABLED` and the three escrow v3 settings on. BE #139 (`cbdf778d`) is merged but not yet deployed |
| Backend `main` | `cbdf778d` |
| Frontend `main` / production | `6f81b0cf` on Vercel (FE #147, #148, #149) |
| Contracts `main` | `5fd7a3b` |
| Registered agents | 1,740 (1,728 on chain); the floor is 1,739, and +1 is the team's smoke agent |
| Escrow v3 XLM | [`CDLGVMX3…B2NY`](https://stellar.expert/explorer/testnet/contract/CDLGVMX3U3VPZOWYVPVGBIRYNRETV5W7J5WVXL2BDZSNXQAAVEHHB2NY) |
| Escrow v3 USDC | [`CBU27OIS…TUUX`](https://stellar.expert/explorer/testnet/contract/CBU27OISDX3ESU7QZ576BOX5L7NTES4EBA34GXDI4P7NVAD5LXQJTUUX) on Circle's testnet USDC SAC |

## 2 · Offline unit suites in this repo (run 2026-12-26)

Run against the product repos' `main` as in section 1, with `ORIZON_BE_DIR`, `ORIZON_FE_DIR` and `ORIZON_SC_DIR` all set, so no cross-repo test is skipped.

| Suite | Command | Result |
| --- | --- | --- |
| Backend | `<BE>/.venv/bin/python -m pytest -c unit/backend/pytest.ini unit/backend` | **229 passed, 13 xfailed** |
| Frontend | `node unit/frontend/run.mjs` | **112 passed, 9 expected fail** (after the fix below) |
| Contract scripts | `python -m pytest -c unit/contracts/scripts/pytest.ini unit/contracts/scripts` | **55 passed, 2 xfailed** |
| Escrow v3 crate | `python unit/contracts/escrow-v3/run.py` | **16 passed**. It compiles and passes on its first build, although PR #13 said it had never been compiled |

**Fix in this PR:** `selection/bind-outage.test.tsx` › "says when it stops asking, and a press starts it again" failed every time: 2 lookups instead of 9. The test rejected every lookup with **one shared error object**. The bind page re-arms its retry when a failure produces a new outage, and a real failed request always does. With a fresh error per lookup, the page retries all 8 times and then says "Stopped retrying automatically". That was a test defect, not a product one.

**Every expected failure names an open product defect**, so the run turns red when one is fixed:

| Repo | Issues | What they pin |
| --- | --- | --- |
| Backend | [#140](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/140) | An admission probe reply or stellar.toml with an over-long integer or deep nesting escapes as an exception instead of a recorded failure |
| Backend | [#141](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/141) | A probe cut off by the total deadline demotes a routable agent as "stellar.toml lost" |
| Backend | [#142](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/142), [#143](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/143) | A lone surrogate in a manifest card crashes the upload route and the signing script; one bad manifest row stops the mirror loading |
| Backend | [#144](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/144), [#145](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/145) | The manifest signing script crashes on a non-API 200, and signs manifests over the API's 8 KiB limit |
| Backend | [#146](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/146) | A cached plan-selection answer renews its 60 s on every read |
| Backend | [#147](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/147) | `/readiness` shows no ingest lag while a full buffer holds the cursor back |
| Backend | [#148](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/issues/148) | The in-memory metrics store orders same-instant outcomes differently from Postgres |
| Frontend | [#150](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/issues/150) | Switching tabs during an outage retry sends another read and spends the retry budget |
| Frontend | [#151](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/issues/151) | The exclusions panel says "have not passed admission" of agents left out for other reasons |
| Frontend | [#152](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/issues/152) | The bind page calls an outage's wait "rate limited" |
| Contracts | [#12](https://github.com/Bl0cksmiths/Orizon-Agents-Smart-Contract-Stellar/issues/12) | `smoke_escrow_v3.sh` loses a sent transaction's hash when a check after it fails |

None of these blocks a Week 2 acceptance criterion. They are follow-ups for the Week 3 backlog.

## 3 · Acceptance criteria

### S2-20 PaymentEscrow v3 — [SC #10](https://github.com/Bl0cksmiths/Orizon-Agents-Smart-Contract-Stellar/pull/10)

| Criterion | Status | Evidence |
| --- | --- | --- |
| `cargo test --locked --all` and `--features wasm-budget` green in CI | Pass | 109 passed, 0 failed; wasm-budget 51 passed; no snapshot drift |
| One test per refusal code 1–14 | Pass | Each code has at least one test; no `mock_all_auths` |
| SEP-41 token, tested on a SAC whose issuer can freeze | Pass | Issuer-flag setup plus 5 freeze tests |
| Holds stay live through the window plus a day | Pass | `ttl_keeps_holds_live_through_the_window_plus_a_day` |
| Live on testnet on the XLM and USDC SACs | Pass | Both contracts report version 3, the team's admin, settler and arbiter, the right token and a 24 h window; on-chain wasm `4a67b43e…a008` = CI artifact (run 50809352344) = local build |

### S2-21 Escrow v3 deploy and address books — [SC #11](https://github.com/Bl0cksmiths/Orizon-Agents-Smart-Contract-Stellar/pull/11), [FE #149](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/pull/149), [BE #139](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/pull/139)

| Criterion | Status | Evidence |
| --- | --- | --- |
| Both ids and their keys and hash in the address book | Pass | `addresses.json` on contracts `main` |
| Deploy transcript and explorer pages | Pass | `escrow-v3-deploy-transcript.txt`; [upload](https://stellar.expert/explorer/testnet/tx/a3146961a5cfd755120cc89df8b00592069a4262fd174e0fc4a874924b5a43f3), [XLM create](https://stellar.expert/explorer/testnet/tx/ac10974e5ea3c30b9c3313a4b1ba4749bcdfa55a96dda5745e9b74f61d613070), [USDC create](https://stellar.expert/explorer/testnet/tx/a450ddc336fc336ab65e0046174c068b82ca2ff2f333bc5d1538e66f9908953b) |
| Held settle on USDC: 0.8 held, 0.2 back to the payer | Pass | [authorize](https://stellar.expert/explorer/testnet/tx/95d48d5ee9604ce7f6628cf498f40e61cdcf7aed48e147537a9c5fc2a11c8cf7), [settle](https://stellar.expert/explorer/testnet/tx/667fa57578eba69fdd86a5348ae10fe15951303ac59d1df21ec230102557c9a9); the contract reads the hold back as `Held` until 27 Dec 12:02 UTC |
| Same on XLM (QA pass) | Pass | [authorize](https://stellar.expert/explorer/testnet/tx/973427ee392c10d15fafd1a50a9b9524561446239a6b6fb6789a01cbe20cd285), [settle](https://stellar.expert/explorer/testnet/tx/e2e08065f2c573d337d8a0310e9fd26a5846598e65d1b0fa050462bd6724b893) |
| Release of the held USDC to the agent owner | Not yet | Opens after 27 Dec 12:02 UTC |
| Drift gates green in all three repos | Pass | BE CI on `cbdf778d`: 8 testnet and 5 mainnet ids, PASS; FE address checks: 7 fallback ids and 28 README ids match |
| Live parity shows v3 as `pend`, then `ok` after the backend reports it | Pass (`pend`) / Not yet (`ok`) | Waits for the BE #139 deploy |
| The chain ingester sees v3 events | Pass | `/readiness.ingest`: `escrow_v3` and `escrow_v3_usdc` watched, 0 ledgers behind, the settle events recorded |

### S2-22 Channel accounts and fee bumps — [BE #135](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/pull/135)

| Criterion | Status | Evidence |
| --- | --- | --- |
| Spike: one fee-bumped transfer lands | Pass | 1/1 |
| "Before": concurrent sends from one account collide | Pass | 1/8 landed |
| Stage A: 24 concurrent transfers through 4 channels | Pass | 24/24, no bad-sequence error reached a caller |
| Stage B: 16 concurrent escrow v3 settles | Pass | 16/16; 16 holds to release after the window |
| Stage C: two processes on the same channels never fail a caller | Not yet | 15/16. The miss was a duplicate: both processes built the identical transaction, which landed once (ledger 6452616). The channel-switch path was not exercised; a fix and a rerun are pending |
| Every production server-key call goes through the channel path | Pass | All 9 call sites use the leased path |
| Live in single mode | Pass | `/readiness.channels.mode = single`, 1 account, as planned |
| A live settle, rating and refund show fee-bump envelopes | Not yet | After the channel secrets go on Render (pool mode) |

### S2-23 Planner on merit — [BE #136](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/pull/136)

| Criterion | Status | Evidence |
| --- | --- | --- |
| Instructions name no agent; the shortlist block is pinned | Pass | `test_claude_planner_prompt`, `test_selection_block` |
| Off-shortlist, wrong-role and blank-reason picks are dropped | Pass | `test_selection_clamp` |
| Operator cards reach the planner only in the user turn | Pass | `test_operator_cards` |
| SEP-53-signed manifests verify; the manifest route works | Pass | `test_agent_manifest.py`, `test_manifest_route.py`; live OpenAPI has `GET/PUT /api/agents/{id}/manifest` |
| A real Freighter-signed manifest upload | Not yet | Needs an operator's wallet |
| An outside agent selected on merit | Not yet | See S2-25 run 4 |

### S2-24 Selection record and routing switch — [BE #137](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/pull/137), [FE #147](https://github.com/Bl0cksmiths/Orizon-Agents-FE-Stellar/pull/147)

| Criterion | Status | Evidence |
| --- | --- | --- |
| "Why this agent" panel and dashboard view | Pass | FE CI: `why-this-agent.test.tsx`, `selection-panel.test.tsx`; this repo's `unit/frontend/selection` |
| Every plan step (planner, kit, fallback, legacy) gets a selection row | Pass | `test_selection_record.py` |
| Routing to outside agents only with admission on | Pass | `test_config_routing_mode.py`, `test_routing_mode.py` |
| Selection routes give counts only, no plan reasons or owners | Pass | Test, plus the live `GET /api/agents/{id}/selection` shape |
| `/readiness` reports `routing_mode` | Pass | `"off"` |
| Live: a selection record for every plan step since the deploy | Not yet / Not checkable | No paid plan since the deploy; the count needs the database |
| Live: `ROUTING_MODE=admitted` with an admitted outside agent in a plan | Not yet | No outside agent admitted yet |

### S2-25 Selection evals and end-to-end run — [BE #138](https://github.com/Bl0cksmiths/Orizon-Agents-BE-Stellar/pull/138)

| Criterion | Status | Evidence |
| --- | --- | --- |
| Selection evals (oracle, null control, fake app) run in CI | Pass | `test_evals_orchestrator_selection_cli.py` |
| Routing off never offers an outside agent | Pass | `test_routing_two_externals.py`, `test_routing_policy.py` |
| E2E run 4: an outside agent chosen on merit and paid | Not yet | Needs two outside operators and an outside buyer |
| Weekly report `reports/selection/2027-W02/REPORT.md` | Not yet | Runs once outside agents are in the shortlists (cap $8) |

## 4 · Not run here

The live Playwright specs in `tests/` were not run for this record. They drive a browser against orizons.xyz, which sits behind bot protection, so the live facts above were taken with GET requests and chain reads instead.

## 5 · Not yet, and what unblocks each

1. **USDC release.** After 27 Dec 12:02 UTC; release is permissionless, signed by a team wallet.
2. **BE #139 deploy.** After it, `/api/stellar/network` lists the v3 ids, and the frontend's live parity turns from `pend` to `ok`.
3. **Stage C rerun.** Each process gets its own payload, and the backend treats a duplicate answer as already submitted.
4. **Channel pool mode.** The channel secrets go on Render after the stage B holds are released.
5. **One paid run on orizons.xyz.** The post-deploy sanity check, and the first selection records.
6. **Outside operators and buyer.** Then `ROUTING_MODE=admitted`, E2E runs 1–4 and the weekly live eval.
