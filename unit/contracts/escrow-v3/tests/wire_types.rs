//! The shapes the backend and ReputationLedger v3 decode.

use crate::support::*;
use orizon_escrow_v3_types::{HoldReceipt, HoldState};
use soroban_sdk::{Env, IntoVal, Map, Symbol, TryFromVal, TryIntoVal, Val};

/// "state is a plain u32 on the wire ... Map 0-3 to the names above; never renumber."
#[test]
fn hold_states_travel_as_the_documented_numbers() {
    let env = Env::default();
    for (state, code) in [
        (HoldState::Held, 0u32),
        (HoldState::Disputed, 1),
        (HoldState::Released, 2),
        (HoldState::Resolved, 3),
    ] {
        let wire: Val = state.into_val(&env);
        assert_eq!(u32::try_from_val(&env, &wire).unwrap(), code);
        assert_eq!(HoldState::try_from_val(&env, &wire).unwrap(), state);
    }
    let unknown: Val = 4u32.into_val(&env);
    assert!(HoldState::try_from_val(&env, &unknown).is_err());
}

/// "Structs travel as an ScMap keyed by field name": a renamed field breaks
/// every reader, and the contract cannot be upgraded.
#[test]
fn a_receipt_is_a_map_with_the_documented_field_names() {
    let w = world();
    let id = w
        .settle(&w.authorize(0, 1, 10), &[(0, 10)])
        .get(0)
        .unwrap();
    let receipt: HoldReceipt = w.escrow.receipt(&id);
    let wire: Val = receipt.into_val(&w.env);
    let map: Map<Symbol, Val> = wire.try_into_val(&w.env).unwrap();
    let names: std::vec::Vec<String> = map.keys().iter().map(|k| k.to_string()).collect();
    assert_eq!(
        names,
        [
            "agent_id", "amount", "auth_id", "hold_id", "job_id", "owner", "payer", "refunded",
            "settled_at", "state"
        ]
    );
}
