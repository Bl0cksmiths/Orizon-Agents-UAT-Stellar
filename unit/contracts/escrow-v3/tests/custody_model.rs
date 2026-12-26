//! Random runs of the escrow against a small model written from the interface
//! document: which moves are allowed, who is paid, and what must stay in
//! custody after every single call.

use crate::support::*;
use orizon_escrow_v3_types::HoldState;
use soroban_sdk::{BytesN, Symbol};

struct Rng(u64);
impl Rng {
    /// splitmix64: the same runs on every machine.
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

#[derive(PartialEq)]
enum Auth {
    Open,
    Settled,
    Reclaimed,
}
struct ModelAuth {
    id: BytesN<32>,
    payer: usize,
    max: i128,
    expires: u64,
    state: Auth,
}
struct ModelHold {
    id: BytesN<32>,
    payer: usize,
    owner: usize,
    amount: i128,
    release_after: u64,
    state: HoldState,
}

fn run(seed: u64, steps: u32) -> [u32; 6] {
    let w = world();
    let mut rng = Rng(seed);
    let (mut auths, mut holds): (std::vec::Vec<ModelAuth>, std::vec::Vec<ModelHold>) =
        Default::default();
    let mut paid = [FUND, FUND, 0, 0]; // payer 0, payer 1, owner 0, owner 1
    let mut now = T0;
    let mut done = [0u32; 6];

    for step in 0..steps {
        let op = rng.below(7);
        let ok = match op {
            0 => {
                let (payer, max) = (rng.below(2), 1 + rng.below(50_000) as i128);
                let expires = now + 1_000;
                let id = w.escrow.authorize(
                    &w.payers[payer],
                    &w.nonce(step),
                    &Symbol::new(&w.env, "pln_00000001"),
                    &max,
                    &expires,
                );
                paid[payer] -= max;
                auths.push(ModelAuth {
                    id,
                    payer,
                    max,
                    expires,
                    state: Auth::Open,
                });
                true
            }
            1 if !auths.is_empty() => {
                let i = rng.below(auths.len());
                let a = &mut auths[i];
                let of: std::vec::Vec<(usize, i128)> = (0..rng.below(4))
                    .map(|_| (rng.below(2), 1 + rng.below(20_000) as i128))
                    .collect();
                let sum: i128 = of.iter().map(|p| p.1).sum();
                let allowed = a.state == Auth::Open && sum <= a.max;
                let got = w.try_settle(&a.id, &of);
                assert_eq!(got.is_ok(), allowed, "settle, seed {seed} step {step}");
                if let Ok(Ok(ids)) = got {
                    a.state = Auth::Settled;
                    paid[a.payer] += a.max - sum;
                    for (id, (owner, amount)) in ids.iter().zip(of) {
                        holds.push(ModelHold {
                            id,
                            payer: a.payer,
                            owner,
                            amount,
                            release_after: now + WINDOW,
                            state: HoldState::Held,
                        });
                    }
                }
                allowed
            }
            2 if !auths.is_empty() => {
                let i = rng.below(auths.len());
                let a = &mut auths[i];
                let allowed = a.state == Auth::Open && now > a.expires;
                let got = w.escrow.try_reclaim(&w.payers[a.payer], &a.id);
                assert_eq!(got.is_ok(), allowed, "reclaim, seed {seed} step {step}");
                if allowed {
                    a.state = Auth::Reclaimed;
                    paid[a.payer] += a.max;
                }
                allowed
            }
            3 if !holds.is_empty() => {
                let i = rng.below(holds.len());
                let h = &mut holds[i];
                let who = rng.below(2);
                let allowed =
                    who == h.payer && h.state == HoldState::Held && now < h.release_after;
                let got = w
                    .escrow
                    .try_open_dispute(&w.payers[who], &h.id, &w.reason());
                assert_eq!(got.is_ok(), allowed, "dispute, seed {seed} step {step}");
                if allowed {
                    h.state = HoldState::Disputed;
                }
                allowed
            }
            4 if !holds.is_empty() => {
                let i = rng.below(holds.len());
                let h = &mut holds[i];
                let bps = [0, 1, rng.below(10_001) as u32, 9_999, 10_000, 10_001][rng.below(6)];
                let allowed = h.state == HoldState::Disputed && bps <= 10_000;
                let got = w.try_resolve(&h.id, bps);
                assert_eq!(got.is_ok(), allowed, "resolve, seed {seed} step {step}");
                if allowed {
                    let refund = h.amount * bps as i128 / 10_000;
                    h.state = HoldState::Resolved;
                    paid[h.payer] += refund;
                    paid[2 + h.owner] += h.amount - refund;
                }
                allowed
            }
            5 if !holds.is_empty() => {
                let i = rng.below(holds.len());
                let h = &mut holds[i];
                let allowed = h.state == HoldState::Held && now >= h.release_after;
                let got = w.escrow.try_release(&h.id);
                assert_eq!(got.is_ok(), allowed, "release, seed {seed} step {step}");
                if allowed {
                    h.state = HoldState::Released;
                    paid[2 + h.owner] += h.amount;
                }
                allowed
            }
            6 => {
                // Mostly small steps; sometimes past expiry or a whole window.
                now += [1, 60, 500, WINDOW][rng.below(4)] * (rng.below(3) == 0) as u64;
                w.at(now);
                false
            }
            _ => false,
        };
        if op < 6 && ok {
            done[op] += 1;
        }

        let open: i128 = auths
            .iter()
            .filter(|a| a.state == Auth::Open)
            .map(|a| a.max)
            .sum();
        let waiting: i128 = holds
            .iter()
            .filter(|h| matches!(h.state, HoldState::Held | HoldState::Disputed))
            .map(|h| h.amount)
            .sum();
        assert_eq!(w.custody(), open + waiting, "custody, seed {seed} step {step}");
        for (who, want) in w.payers.iter().chain(&w.owners).zip(paid) {
            assert_eq!(w.balance(who), want, "balance, seed {seed} step {step}");
        }
    }
    for h in &holds {
        assert_eq!(w.escrow.hold(&h.id).state, h.state);
    }
    done
}

/// Invariants 1, 2, 3, 5 and 6 of the interface document, after every call.
#[test]
fn custody_equals_what_is_owed_after_every_call_of_random_runs() {
    let mut total = [0u32; 6];
    for seed in 1..=12 {
        for (sum, n) in total.iter_mut().zip(run(seed, 250)) {
            *sum += n;
        }
    }
    // A run that never reached some move would prove nothing about it.
    assert!(total.iter().all(|n| *n >= 10), "moves made: {total:?}");
}
