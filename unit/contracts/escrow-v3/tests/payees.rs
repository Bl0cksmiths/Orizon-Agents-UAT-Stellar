//! Who a hold pays.

use crate::support::*;

/// "owner: registry.owner_of(agent_id) at settle; release and resolve pay it."
#[test]
fn a_later_change_of_owner_does_not_redirect_existing_holds() {
    let w = world();
    let holds = w.settle(&w.authorize(0, 1, 300), &[(0, 100), (0, 200)]);
    let (released, resolved) = (holds.get(0).unwrap(), holds.get(1).unwrap());
    w.dispute(0, &resolved);
    w.registry.set_owner(&w.agents[0], &w.owners[1]);

    w.try_resolve(&resolved, 0).unwrap().unwrap();
    w.at(T0 + WINDOW);
    w.escrow.release(&released);
    assert_eq!((w.balance(&w.owners[0]), w.balance(&w.owners[1])), (300, 0));
}

/// "it calls the registry's owner_of once per distinct agent" (OD-D4), and the
/// saved lookup must not give one agent another agent's owner.
#[test]
fn each_distinct_agent_is_looked_up_once_and_keeps_its_own_owner() {
    let w = world();
    let of = [(0, 1), (1, 2), (0, 4), (1, 8), (0, 16)];
    let holds = w.settle(&w.authorize(0, 1, 100), &of);
    assert_eq!(w.registry.lookups(), 2);
    for (id, (agent, amount)) in holds.iter().zip(of) {
        let h = w.escrow.hold(&id);
        assert_eq!((h.owner, h.amount), (w.owners[agent].clone(), amount));
    }
}
