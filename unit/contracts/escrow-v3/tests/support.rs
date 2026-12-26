//! One escrow over a real asset contract and a scripted registry.
//!
//! Signatures are mocked wholesale here: the product suite already pins every
//! call's exact authorization tree. These tests are about money and state.

use orizon_payment_escrow_v3::{Error, PaymentEscrowV3, PaymentEscrowV3Client, Payout};
use soroban_sdk::{
    contract, contractimpl,
    testutils::{Address as _, EnvTestConfig, IssuerFlags, Ledger as _, LedgerInfo},
    token, Address, BytesN, ConversionError, Env, InvokeError, Symbol, Vec,
};

pub const T0: u64 = 1_000;
pub const EXPIRES: u64 = 2_000;
pub const WINDOW: u64 = 86_400;
pub const FUND: i128 = 1_000_000_000;

pub type TryResult<T, C = ConversionError> = Result<Result<T, C>, Result<Error, InvokeError>>;

/// A registry whose owners a test can change, and which counts its lookups.
#[contract]
pub struct ScriptedRegistry;

#[contractimpl]
impl ScriptedRegistry {
    pub fn set_owner(env: Env, id: Symbol, owner: Address) {
        env.storage().persistent().set(&id, &owner);
    }
    pub fn owner_of(env: Env, id: Symbol) -> Address {
        let n: u32 = env.storage().instance().get(&0u32).unwrap_or(0);
        env.storage().instance().set(&0u32, &(n + 1));
        env.storage().persistent().get(&id).unwrap()
    }
    pub fn lookups(env: Env) -> u32 {
        env.storage().instance().get(&0u32).unwrap_or(0)
    }
}

pub struct World {
    pub env: Env,
    pub settler: Address,
    pub arbiter: Address,
    pub payers: [Address; 2],
    pub owners: [Address; 2],
    pub agents: [Symbol; 2],
    pub token: token::TokenClient<'static>,
    pub sac: token::StellarAssetClient<'static>,
    pub registry: ScriptedRegistryClient<'static>,
    pub escrow: PaymentEscrowV3Client<'static>,
}

pub fn world() -> World {
    world_with(WINDOW, 3_110_400)
}

/// `max_ttl` is the network's longest entry lifetime, in ledgers.
pub fn world_with(window: u64, max_ttl: u32) -> World {
    let env = Env::new_with_config(EnvTestConfig {
        capture_snapshot_at_drop: false,
    });
    env.ledger().set(LedgerInfo {
        timestamp: T0,
        protocol_version: 25,
        sequence_number: 100,
        network_id: [0; 32],
        base_reserve: 10,
        min_temp_entry_ttl: 16,
        min_persistent_entry_ttl: 500_000u32.min(max_ttl),
        max_entry_ttl: max_ttl,
    });
    env.mock_all_auths();
    env.cost_estimate().budget().reset_unlimited();

    let payers = [Address::generate(&env), Address::generate(&env)];
    let owners = [Address::generate(&env), Address::generate(&env)];
    let agents = [Symbol::new(&env, "agent_a"), Symbol::new(&env, "agent_b")];
    let (settler, arbiter) = (Address::generate(&env), Address::generate(&env));

    let asset = env.register_stellar_asset_contract_v2(Address::generate(&env));
    asset.issuer().set_flag(IssuerFlags::RevocableFlag);
    let token_id = asset.address();
    let sac = token::StellarAssetClient::new(&env, &token_id);
    for p in &payers {
        sac.mint(p, &FUND);
    }

    let registry = ScriptedRegistryClient::new(&env, &env.register(ScriptedRegistry, ()));
    for (id, owner) in agents.iter().zip(&owners) {
        registry.set_owner(id, owner);
    }
    let escrow_id = env.register(
        PaymentEscrowV3,
        (
            Address::generate(&env),
            token_id.clone(),
            registry.address.clone(),
            settler.clone(),
            arbiter.clone(),
            window,
        ),
    );
    World {
        token: token::TokenClient::new(&env, &token_id),
        escrow: PaymentEscrowV3Client::new(&env, &escrow_id),
        env,
        settler,
        arbiter,
        payers,
        owners,
        agents,
        sac,
        registry,
    }
}

impl World {
    pub fn nonce(&self, n: u32) -> BytesN<16> {
        let mut b = [0u8; 16];
        b[..4].copy_from_slice(&n.to_be_bytes());
        BytesN::from_array(&self.env, &b)
    }
    pub fn reason(&self) -> BytesN<32> {
        BytesN::from_array(&self.env, &[9; 32])
    }
    pub fn at(&self, timestamp: u64) {
        self.env.ledger().with_mut(|l| l.timestamp = timestamp);
    }
    pub fn payouts(&self, of: &[(usize, i128)]) -> Vec<Payout> {
        let mut v = Vec::new(&self.env);
        for (agent, amount) in of {
            v.push_back(Payout {
                agent_id: self.agents[*agent].clone(),
                amount: *amount,
            });
        }
        v
    }
    pub fn try_authorize(&self, payer: usize, n: u32, max: i128) -> TryResult<BytesN<32>> {
        let label = Symbol::new(&self.env, "pln_00000001");
        self.escrow
            .try_authorize(&self.payers[payer], &self.nonce(n), &label, &max, &EXPIRES)
    }
    pub fn authorize(&self, payer: usize, n: u32, max: i128) -> BytesN<32> {
        self.try_authorize(payer, n, max).unwrap().unwrap()
    }
    pub fn try_settle(
        &self,
        auth: &BytesN<32>,
        of: &[(usize, i128)],
    ) -> TryResult<Vec<BytesN<32>>> {
        let job = BytesN::from_array(&self.env, &[7; 16]);
        self.escrow
            .try_settle(&self.settler, auth, &job, &self.payouts(of))
    }
    pub fn settle(&self, auth: &BytesN<32>, of: &[(usize, i128)]) -> Vec<BytesN<32>> {
        self.try_settle(auth, of).unwrap().unwrap()
    }
    pub fn dispute(&self, payer: usize, hold: &BytesN<32>) {
        self.escrow
            .open_dispute(&self.payers[payer], hold, &self.reason());
    }
    pub fn try_resolve(
        &self,
        hold: &BytesN<32>,
        bps: u32,
    ) -> TryResult<(i128, i128), soroban_sdk::Error> {
        self.escrow
            .try_resolve(&self.arbiter, hold, &bps, &self.reason())
    }
    pub fn custody(&self) -> i128 {
        self.token.balance(&self.escrow.address)
    }
    pub fn balance(&self, who: &Address) -> i128 {
        self.token.balance(who)
    }
}

pub fn refusal<T: core::fmt::Debug, C: core::fmt::Debug>(r: TryResult<T, C>) -> Error {
    match r {
        Err(Ok(e)) => e,
        other => panic!("expected a contract error, got {other:?}"),
    }
}
