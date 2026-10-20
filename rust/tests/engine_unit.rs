//! Rust unit tests for the Sentinel engine (pub API only).
//!
//! Run: cargo test --release  (release profile matters — a debug build
//! inflates stabilize latency ~14x, which invalidates performance numbers)

use az_sentinel_core::engine::EngineState as SentinelEngine;

fn lcg_stream(seed: u64, n: usize, mean: f64, std: f64) -> Vec<f64> {
    // Deterministic pseudo-Gaussian stream (sum of uniforms), no RNG crate.
    let mut state = seed.max(1);
    let mut next = move || {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        ((state >> 33) as f64) / ((1u64 << 31) as f64) - 1.0
    };
    (0..n)
        .map(|_| {
            let u = (next() + next() + next() + next()) / 4.0;
            mean + std * u * 2.0
        })
        .collect()
}

fn small_engine() -> SentinelEngine {
    // (EngineState: the Rust-side engine; the PyO3 wrapper rejects empty
    // windows at the binding layer, the inner engine must still not panic.)
    SentinelEngine::new(6, 6, 2, 7, 5)
}

#[test]
fn deterministic_same_seed_same_output() {
    let mut a = small_engine();
    let mut b = small_engine();
    for i in 0..3 {
        let w = lcg_stream(100 + i, 100, 0.0, 1.0);
        let out_a = a.stabilize(w.clone(), None);
        let out_b = b.stabilize(w, None);
        assert_eq!(out_a.drift_score, out_b.drift_score);
        assert_eq!(out_a.stabilized_vector, out_b.stabilized_vector);
    }
}

#[test]
fn nan_and_inf_inputs_produce_finite_output() {
    let mut eng = small_engine();
    let mut w = lcg_stream(7, 100, 0.0, 1.0);
    w[0] = f64::NAN;
    w[1] = f64::INFINITY;
    w[2] = f64::NEG_INFINITY;
    let out = eng.stabilize(w, None);
    assert!(out.drift_score.is_finite());
    assert!(out.stabilized_vector.iter().all(|v| v.is_finite()));
    assert_eq!(out.stabilized_vector.len(), 24);
}

#[test]
fn empty_and_short_windows_do_not_panic() {
    let mut eng = small_engine();
    let out = eng.stabilize(vec![], None);
    assert!(out.drift_score.is_finite());
    let out = eng.stabilize(vec![1.0, 2.0, 3.0], None);
    assert!(out.drift_score.is_finite());
    assert!((0.0..=1.0).contains(&out.drift_score));
}

#[test]
fn baseline_discriminates_level_shift() {
    let mut eng = small_engine();
    for i in 0..6 {
        eng.stabilize(lcg_stream(200 + i, 100, 0.0, 1.0), None);
    }
    let stable = eng.stabilize(lcg_stream(300, 100, 0.0, 1.0), None);
    let shifted = eng.stabilize(lcg_stream(301, 100, 2.0, 1.0), None);
    assert!(
        shifted.drift_score > stable.drift_score + 0.2,
        "shifted {} should clearly exceed stable {}",
        shifted.drift_score,
        stable.drift_score
    );
    assert!(shifted.drift_score >= 0.45, "shifted {} below alarm", shifted.drift_score);
}

#[test]
fn baseline_snapshot_restore_roundtrip() {
    let mut eng = small_engine();
    for i in 0..6 {
        eng.stabilize(lcg_stream(400 + i, 100, 0.0, 1.0), None);
    }
    let snap = eng.baseline_snapshot();
    assert!(snap.ready);
    let mut restored = small_engine();
    restored
        .restore_baseline(snap.clone())
        .expect("restore must succeed");
    let snap2 = restored.baseline_snapshot();
    assert!(snap2.ready);
    assert_eq!(snap2.mean, snap.mean);
    assert_eq!(snap2.bins, snap.bins);
}

#[test]
fn drift_score_stays_bounded() {
    let mut eng = small_engine();
    for i in 0..8 {
        let out = eng.stabilize(lcg_stream(500 + i, 100, 5.0, 4.0), None);
        assert!((0.0..=1.0).contains(&out.drift_score));
    }
}
