//! Amounts, ids, windows and lifetimes at their edges.

use crate::support::*;
use orizon_escrow_v3_types::HoldState;
use orizon_payment_escrow_v3::{DataKey, Error, MAX_WINDOW_SECS};
use soroban_sdk::{
    testutils::{storage::Persistent as _, Ledger as _},
    BytesN,
};

const DAY_IN_LEDGERS: u32 = 17_280;

/// A negative payout would let the others add up to more than the custody.
#[test]
fn a_negative_payout_cannot_hide_an_overspend() {
    let w = world();
    let a = w.authorize(0, 1, 1_000);
    w.authorize(1, 1, 5_000); // someone else's custody, which must not be touched
    assert_eq!(
        refusal(w.try_settle(&a, &[(0, 1_500), (1, -500)])),
        Error::BadAmount
    );
    assert_eq!(w.custody(), 6_000);
    assert!(!w.escrow.authorization(&a).settled);
}

#[test]
fn a_settled_authorization_with_no_holds_cannot_be_reclaimed_for_a_second_return() {
    let w = world();
    let a = w.authorize(0, 1, 1_000);
    w.authorize(1, 1, 1_000);
    w.settle(&a, &[]);
    w.at(EXPIRES + 1);
    assert_eq!(
        refusal(w.escrow.try_reclaim(&w.payers[0], &a)),
        Error::Replay
    );
    assert_eq!((w.balance(&w.payers[0]), w.custody()), (FUND, 1_000));
}

#[test]
fn a_nonce_stays_used_after_its_authorization_has_ended() {
    let w = world();
    let settled = w.authorize(0, 1, 1_000);
    w.settle(&settled, &[(0, 400)]);
    assert_eq!(refusal(w.try_authorize(0, 1, 1_000)), Error::AlreadyExists);

    let reclaimed = w.authorize(0, 2, 1_000);
    w.at(EXPIRES + 1);
    w.escrow.reclaim(&w.payers[0], &reclaimed);
    w.at(T0);
    assert_eq!(refusal(w.try_authorize(0, 2, 1_000)), Error::AlreadyExists);
    assert_eq!(w.custody(), 400);
}

#[test]
fn a_failed_authorize_leaves_its_nonce_free() {
    let w = world();
    assert!(w.try_authorize(0, 1, FUND + 1).is_err());
    assert_eq!(w.custody(), 0);
    w.authorize(0, 1, FUND);
    assert_eq!(w.custody(), FUND);
}

/// Nonces belong to a payer, so nobody can use up another wallet's.
#[test]
fn two_payers_with_the_same_nonce_have_separate_authorizations() {
    let w = world();
    let (a, b) = (w.authorize(0, 1, 1_000), w.authorize(1, 1, 2_000));
    assert_ne!(a, b);
    w.settle(&a, &[(0, 1_000)]);
    assert!(!w.escrow.authorization(&b).settled);
    w.at(EXPIRES + 1);
    assert_eq!(w.escrow.reclaim(&w.payers[1], &b), 2_000);
    assert_eq!(w.custody(), 1_000);
}

/// "refund = floor(amount * refund_bps / 10,000) to the payer, paid = amount -
/// refund to the owner (the operator keeps the rounding dust)".
#[test]
fn small_holds_round_the_refund_down_and_pay_out_every_unit() {
    for (n, (amount, bps, refund)) in [
        (1, 1, 0),
        (1, 9_999, 0),
        (1, 10_000, 1),
        (9_999, 1, 0),
        (10_000, 1, 1),
        (10_001, 9_999, 9_999),
        (3, 3_334, 1),
        (3, 3_333, 0),
    ]
    .into_iter()
    .enumerate()
    {
        let w = world();
        let hold = w
            .settle(&w.authorize(0, n as u32, amount), &[(0, amount)])
            .get(0)
            .unwrap();
        w.dispute(0, &hold);
        let got = w.try_resolve(&hold, bps).unwrap().unwrap();
        assert_eq!(got, (refund, amount - refund), "{amount} at {bps} bps");
        assert_eq!(w.balance(&w.payers[0]), FUND - amount + refund);
        assert_eq!(w.balance(&w.owners[0]), amount - refund);
        assert_eq!((w.custody(), w.escrow.hold(&hold).refunded), (0, refund));
    }
}

/// "BadAmount: the refund product overflows". The largest hold that can be
/// refunded is i128::MAX / 10,000; one more unit can only be rejected (0 bps).
#[test]
fn the_refund_product_is_checked_at_its_exact_limit() {
    let limit = i128::MAX / 10_000;
    for (amount, refundable) in [(limit, true), (limit + 1, false)] {
        let w = world();
        w.sac.mint(&w.payers[0], &(amount - FUND));
        let hold = w
            .settle(&w.authorize(0, 1, amount), &[(0, amount)])
            .get(0)
            .unwrap();
        w.dispute(0, &hold);
        if refundable {
            assert_eq!(
                w.try_resolve(&hold, 10_000).unwrap().unwrap(),
                (amount, 0)
            );
        } else {
            assert_eq!(refusal(w.try_resolve(&hold, 10_000)), Error::BadAmount);
            assert_eq!(w.escrow.hold(&hold).state, HoldState::Disputed);
            assert_eq!(w.try_resolve(&hold, 0).unwrap().unwrap(), (0, amount));
        }
        assert_eq!(w.custody(), 0);
    }
}

/// With the shortest window the dispute and release boundaries still meet
/// without overlapping: one second to dispute, then releasable.
#[test]
fn a_one_second_window_has_one_disputable_second() {
    let w = world_with(1, 3_110_400);
    let holds = w.settle(&w.authorize(0, 1, 30), &[(0, 10), (1, 20)]);
    let (first, second) = (holds.get(0).unwrap(), holds.get(1).unwrap());
    assert_eq!(refusal(w.escrow.try_release(&first)), Error::WindowOpen);
    w.dispute(0, &first);
    w.at(T0 + 1);
    assert_eq!(
        refusal(
            w.escrow
                .try_open_dispute(&w.payers[0], &second, &w.reason())
        ),
        Error::WindowClosed
    );
    assert_eq!(w.escrow.release(&second), 20);
    assert_eq!(refusal(w.escrow.try_release(&first)), Error::BadState);
}

fn hold_ttl(w: &World, hold: &BytesN<32>) -> u32 {
    w.env.as_contract(&w.escrow.address, || {
        w.env
            .storage()
            .persistent()
            .get_ttl(&DataKey::Hold(hold.clone()))
    })
}

/// "With the window capped at 30 days, a hold always lives far past
/// release_after + 1 day."
#[test]
fn a_hold_outlives_the_longest_window_by_more_than_a_day() {
    let w = world_with(MAX_WINDOW_SECS, 3_110_400);
    let hold = w
        .settle(&w.authorize(0, 1, 10), &[(0, 10)])
        .get(0)
        .unwrap();
    assert_eq!(w.escrow.hold(&hold).release_after, T0 + 30 * 86_400);
    assert!(hold_ttl(&w, &hold) > 31 * DAY_IN_LEDGERS);
}

/// The 180-day extension is "clamped to the network maximum", so a network
/// that allows less must not make a call fail.
#[test]
fn a_network_with_a_lower_entry_lifetime_still_settles_and_releases() {
    let w = world_with(WINDOW, 60 * DAY_IN_LEDGERS);
    let hold = w
        .settle(&w.authorize(0, 1, 10), &[(0, 10)])
        .get(0)
        .unwrap();
    assert_eq!(hold_ttl(&w, &hold), w.env.storage().max_ttl());
    w.at(T0 + WINDOW);
    assert_eq!(w.escrow.release(&hold), 10);
}

/// "renewed at most once a day": a dispute a few ledgers short of a day later
/// pays no rent, one a day later puts the hold back to its full lifetime.
#[test]
fn a_dispute_renews_the_hold_once_a_day_has_gone_by() {
    for (elapsed, renewed) in [(DAY_IN_LEDGERS - 10, false), (DAY_IN_LEDGERS + 10, true)] {
        let w = world_with(MAX_WINDOW_SECS, 3_110_400);
        let hold = w
            .settle(&w.authorize(0, 1, 10), &[(0, 10)])
            .get(0)
            .unwrap();
        let full = hold_ttl(&w, &hold);
        w.env.ledger().with_mut(|l| {
            l.sequence_number += elapsed;
            l.timestamp += u64::from(elapsed) * 5;
        });
        w.dispute(0, &hold);
        let want = if renewed { full } else { full - elapsed };
        assert_eq!(hold_ttl(&w, &hold), want, "after {elapsed} ledgers");
    }
}
