use std::collections::{BTreeMap, BTreeSet, VecDeque};

#[derive(Debug, Clone)]
pub struct EngineOutput {
    pub stabilized_vector: Vec<f64>, // always len 24
    pub drift_score: f64,            // [0, 1]
    pub euler_chi: f64,
    pub genus: f64,
    pub beta0: f64,
    pub beta1: f64,
    pub energy_level: f64,
    pub stress_level: f64,
    pub drift_ema: f64,
    pub drift_trend: f64,
    pub topology_volatility: f64,
    pub surgery_rate: f64,
    pub surgery_total: f64,
    // Reference-baseline drift (standard statistics, compared against a frozen warm-up baseline)
    pub baseline_ready: f64,
    pub baseline_drift: f64,
    pub level_shift: f64,
    pub scale_shift: f64,
    pub psi: f64,
    pub embedding_shift: f64,
    pub hrm_score: f64,
    // HRM expansion: data-coupled mesh diagnostics
    pub mesh_coherence: f64,      // [0,1] alignment of mesh with input structure
    pub persistent_genus: f64,   // topological memory (EMA of genus)
    pub data_plasticity: f64,    // [0,1] adaptive surgery rate
}

const BASELINE_MAX_SAMPLES: usize = 4096;
// PSI bin edges, in units of reference standard deviation around the reference mean.
const PSI_EDGES: [f64; 7] = [-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0];

#[derive(Debug, Clone, Default)]
struct Baseline {
    target_windows: u64,
    windows_seen: u64,
    samples: Vec<f64>,
    emb_sum: Option<Vec<f64>>,
    emb_count: u64,
    ready: bool,
    mean: f64,
    std: f64,
    scale: f64,
    bins: [f64; 8],
    ref_n: f64,
    embedding: Option<Vec<f64>>,
}

fn stats(values: &[f64]) -> (f64, f64) {
    let n = values.len().max(1) as f64;
    let mean = values.iter().sum::<f64>() / n;
    let var = values.iter().map(|x| (x - mean) * (x - mean)).sum::<f64>() / n;
    (mean, var.sqrt())
}

fn bin_fractions(values: &[f64], mean: f64, scale: f64) -> [f64; 8] {
    let mut counts = [0.0_f64; 8];
    for v in values {
        let z = (v - mean) / scale;
        let idx = PSI_EDGES.iter().filter(|e| z >= **e).count();
        counts[idx] += 1.0;
    }
    let n = values.len().max(1) as f64;
    // Laplace smoothing keeps PSI finite when a bin is empty.
    for c in counts.iter_mut() {
        *c = (*c + 0.5) / (n + 4.0);
    }
    counts
}

fn cosine_distance(a: &[f64], b: &[f64]) -> Option<f64> {
    if a.len() != b.len() || a.is_empty() {
        return None;
    }
    let dot: f64 = a.iter().zip(b).map(|(x, y)| x * y).sum();
    let na = a.iter().map(|x| x * x).sum::<f64>().sqrt();
    let nb = b.iter().map(|x| x * x).sum::<f64>().sqrt();
    if na < 1e-12 || nb < 1e-12 {
        return None;
    }
    Some(((1.0 - dot / (na * nb)) / 2.0).clamp(0.0, 1.0))
}

impl Baseline {
    fn new(target_windows: u64) -> Self {
        Self { target_windows: target_windows.max(1), ..Default::default() }
    }

    fn observe(&mut self, metrics: &[f64], embedding: Option<&[f64]>) {
        if self.ready {
            return;
        }
        for v in metrics {
            if self.samples.len() < BASELINE_MAX_SAMPLES {
                self.samples.push(*v);
            }
        }
        if let Some(e) = embedding {
            match &mut self.emb_sum {
                None => {
                    self.emb_sum = Some(e.to_vec());
                    self.emb_count = 1;
                }
                Some(sum) if sum.len() == e.len() => {
                    for (s, x) in sum.iter_mut().zip(e) {
                        *s += x;
                    }
                    self.emb_count += 1;
                }
                _ => {}
            }
        }
        self.windows_seen += 1;
        if self.windows_seen >= self.target_windows && !self.samples.is_empty() {
            let (mean, std) = stats(&self.samples);
            self.mean = mean;
            self.std = std;
            self.scale = std.max(0.05 * mean.abs()).max(1e-3);
            self.bins = bin_fractions(&self.samples, mean, self.scale);
            self.ref_n = self.samples.len() as f64;
            self.embedding = self
                .emb_sum
                .as_ref()
                .map(|s| s.iter().map(|x| x / self.emb_count.max(1) as f64).collect());
            self.ready = true;
            self.samples.clear();
            self.samples.shrink_to_fit();
        }
    }

    /// Returns (level_shift, scale_shift, psi, embedding_shift). All but psi are mapped to [0, 1];
    /// psi is bias-corrected and floored at zero.
    fn compare(&self, metrics: &[f64], embedding: Option<&[f64]>) -> (f64, f64, f64, f64) {
        let (mean, std) = stats(metrics);
        let level = ((mean - self.mean).abs() / self.scale / 3.0).tanh();
        let n = metrics.len().max(2) as f64;
        let floor = self.scale * 0.1;
        // Subtract the sampling noise of a log-std estimate (~1/sqrt(2(n-1))) so a stable
        // stream scores near zero instead of flagging ordinary small-sample variation.
        let log_ratio = ((std + floor) / (self.std + floor)).ln().abs();
        let scale_noise = 2.0 / (2.0 * (n - 1.0)).sqrt();
        let scale_shift = (log_ratio - scale_noise).max(0.0).tanh();
        let cur = bin_fractions(metrics, self.mean, self.scale);
        let psi: f64 = cur
            .iter()
            .zip(self.bins.iter())
            .map(|(a, e)| (a - e) * (a / e).ln())
            .sum();
        // Expected PSI under no shift is roughly (bins - 1) * (1/n + 1/n_ref); remove that bias
        // (doubled for margin) so small windows don't produce false alarms.
        let psi = psi - 2.0 * 7.0 * (1.0 / n + 1.0 / self.ref_n);
        let emb = match (embedding, &self.embedding) {
            (Some(e), Some(r)) => (cosine_distance(e, r).unwrap_or(0.0) / 0.15).tanh(),
            _ => 0.0,
        };
        (level, scale_shift, psi.max(0.0), emb)
    }
}

/// Plain-data copy of the reference baseline, so a stateless deployment can persist it
/// (e.g. in Redis) and restore it into a fresh engine on the next request.
#[derive(Debug, Clone, Default)]
pub struct BaselineSnapshot {
    pub target_windows: u64,
    pub windows_seen: u64,
    pub samples: Vec<f64>,
    pub emb_sum: Option<Vec<f64>>,
    pub emb_count: u64,
    pub ready: bool,
    pub mean: f64,
    pub std: f64,
    pub scale: f64,
    pub bins: Vec<f64>,
    pub ref_n: f64,
    pub embedding: Option<Vec<f64>>,
}

#[derive(Debug, Clone)]
pub struct EngineState {
    nx: usize,
    ny: usize,
    n_fields: usize,
    seed: u64,
    tick: u64,
    rng_state: u64,
    state_vec: [f64; 24],
    vertices: Vec<[f64; 2]>,
    faces: BTreeSet<[usize; 3]>,
    edges: BTreeSet<(usize, usize)>,
    phi: Vec<Vec<f64>>, // n_fields x n_vertices
    drift_ema: f64,
    drift_trend: f64,
    energy_ema: f64,
    stress_ema: f64,
    topology_volatility_ema: f64,
    surgery_events: u64,
    surgery_trials: u64,
    baseline: Baseline,
    // HRM expansion: data-coupled mesh dynamics
    edge_coupling: BTreeMap<(usize, usize), f64>, // data-driven edge weights [0.5, 1.5]
    persistent_genus: f64,                        // EMA of genus = topological memory
    mesh_coherence: f64,                         // [0,1] alignment of mesh with input structure
    data_plasticity: f64,                        // [0,1] adaptive surgery rate modulator
}

impl EngineState {
    pub fn new(nx: usize, ny: usize, n_fields: usize, seed: u64, baseline_windows: u64) -> Self {
        let mut state = Self {
            nx: nx.max(2),
            ny: ny.max(2),
            n_fields: n_fields.max(1),
            seed,
            tick: 0,
            rng_state: seed ^ 0x9E37_79B9_7F4A_7C15,
            state_vec: [0.0_f64; 24],
            vertices: Vec::new(),
            faces: BTreeSet::new(),
            edges: BTreeSet::new(),
            phi: Vec::new(),
            drift_ema: 0.0,
            drift_trend: 0.0,
            energy_ema: 0.0,
            stress_ema: 0.0,
            topology_volatility_ema: 0.0,
            surgery_events: 0,
            surgery_trials: 0,
            baseline: Baseline::new(baseline_windows),
            edge_coupling: BTreeMap::new(),
            persistent_genus: 0.0,
            mesh_coherence: 0.5,
            data_plasticity: 0.5,
        };

        for (i, v) in state.state_vec.iter_mut().enumerate() {
            let t = (seed as f64 * 0.013) + (i as f64 * 0.37);
            *v = (t.sin() * 0.5 + t.cos() * 0.25).clamp(-1.0, 1.0);
        }

        state.make_initial_complex();
        state.initialize_fields();
        state
    }

    pub fn stabilize(&mut self, metric_window: Vec<f64>, embedding: Option<Vec<f64>>) -> EngineOutput {
        let clean_metrics: Vec<f64> = metric_window
            .into_iter()
            .map(|x| if x.is_finite() { x } else { 0.0 })
            .collect();

        let n = clean_metrics.len().max(1) as f64;
        let metric_mean = clean_metrics.iter().sum::<f64>() / n;
        let metric_var = clean_metrics
            .iter()
            .map(|x| {
                let d = *x - metric_mean;
                d * d
            })
            .sum::<f64>()
            / n;
        let metric_std = metric_var.sqrt();

        let metric_abs_mean = clean_metrics.iter().map(|x| x.abs()).sum::<f64>() / n;
        let scale = (metric_std + 0.5 * metric_abs_mean + 1e-6).max(1e-6);
        let anchors = self.sample_24(&clean_metrics);

        let clean_embedding: Option<Vec<f64>> = embedding
            .map(|v| v.into_iter().map(|x| if x.is_finite() { x } else { 0.0 }).collect::<Vec<f64>>())
            .filter(|v| !v.is_empty());

        let (emb_mean, emb_energy) = match clean_embedding.clone() {
            Some(v) if !v.is_empty() => {
                let finite_vals: Vec<f64> = v.into_iter().filter(|x| x.is_finite()).collect();
                if finite_vals.is_empty() {
                    (0.0, 0.0)
                } else {
                    let denom = finite_vals.len() as f64;
                    let m = finite_vals.iter().sum::<f64>() / denom;
                    let e = finite_vals.iter().map(|x| x * x).sum::<f64>() / denom;
                    (m, e.sqrt())
                }
            }
            _ => (0.0, 0.0),
        };

        let mut target24 = [0.0_f64; 24];
        for i in 0..24 {
            target24[i] = ((anchors[i] - metric_mean) / scale).tanh();
        }

        let steps = clean_metrics.len().clamp(24, 220);
        // HRM expansion: couple mesh topology to input data structure
        self.couple_mesh_to_data(&clean_metrics);
        let dt = 0.0015 + 0.0005 * (metric_std.tanh().abs());

        for local_step in 0..steps {
            self.step(dt, local_step as u64, &target24, emb_mean, emb_energy);
        }

        let innovation = self
            .state_vec
            .iter()
            .zip(target24.iter())
            .map(|(s, t)| (s - t).abs())
            .sum::<f64>()
            / 24.0;

        let spread = self.state_vec.iter().map(|v| v.abs()).sum::<f64>() / 24.0;
        let volatility = (metric_std / (metric_abs_mean + 1e-6)).tanh().abs();

        let euler_chi = self.euler_characteristic();
        let genus = self.genus();
        let (beta0, beta1) = self.betti_numbers();

        let stress_now_vec = self.stress();
        let stress_level = if stress_now_vec.is_empty() {
            0.0
        } else {
            stress_now_vec.iter().sum::<f64>() / (stress_now_vec.len() as f64)
        };

        let energy_level = self.energy();

        // HRM EXPANSION: Use data-coupled topology pressure with coherence weighting.
        // When mesh coherence is high (mesh reflects input structure), the HRM
        // contributes more meaningfully. When low, fall back to original weighting.
        let topology_pressure = self.expanded_topology_pressure();
        // Dynamic rebalancing: topology weight scales with coherence
        // Base 20% → up to 35% when fully coherent
        let topo_weight = 0.20 + 0.15 * self.mesh_coherence;
        let remaining = 1.0 - topo_weight;
        // Rebalance innovation/volatility/spread proportionally
        let hrm_score = (remaining * 0.50 * innovation
            + remaining * 0.30 * volatility
            + remaining * 0.20 * spread
            + topo_weight * topology_pressure)
            .clamp(0.0, 1.0);

        // Reference-baseline comparison. During warm-up the baseline is being learned and
        // the score falls back to the HRM heuristic alone.
        let (baseline_ready, level_shift, scale_shift, psi, embedding_shift) = if self.baseline.ready {
            let (l, sc, p, e) = self.baseline.compare(&clean_metrics, clean_embedding.as_deref());
            (true, l, sc, p, e)
        } else {
            self.baseline.observe(&clean_metrics, clean_embedding.as_deref());
            (false, 0.0, 0.0, 0.0, 0.0)
        };
        let psi_score = (psi / 0.25).tanh();
        let baseline_drift = level_shift.max(scale_shift).max(psi_score).max(embedding_shift);
        // HRM EXPANSION: Coherence-weighted blend of baseline statistics and HRM.
        // When mesh is data-coupled (high coherence), HRM gets up to 50% weight.
        // When decoupled (low coherence), fall back to 35% (original).
        let hrm_weight = 0.35 + 0.15 * self.mesh_coherence;
        let baseline_weight = 1.0 - hrm_weight;
        let drift_score = if baseline_ready {
            (baseline_weight * baseline_drift + hrm_weight * hrm_score).clamp(0.0, 1.0)
        } else {
            hrm_score
        };

        let prev_drift_ema = self.drift_ema;
        self.drift_ema = 0.90 * self.drift_ema + 0.10 * drift_score;
        self.drift_trend = self.drift_ema - prev_drift_ema;
        self.energy_ema = 0.92 * self.energy_ema + 0.08 * energy_level;
        self.stress_ema = 0.92 * self.stress_ema + 0.08 * stress_level;

        let raw_topo_volatility = (self.genus().abs() + beta1.abs() + (self.euler_characteristic() / 10.0).abs())
            .clamp(0.0, 20.0)
            / 20.0;
        self.topology_volatility_ema = 0.90 * self.topology_volatility_ema + 0.10 * raw_topo_volatility;

        let surgery_rate = if self.surgery_trials == 0 {
            0.0
        } else {
            (self.surgery_events as f64) / (self.surgery_trials as f64)
        };

        EngineOutput {
            stabilized_vector: self.state_vec.to_vec(),
            drift_score,
            euler_chi,
            genus,
            beta0,
            beta1,
            energy_level: self.energy_ema,
            stress_level: self.stress_ema,
            drift_ema: self.drift_ema,
            drift_trend: self.drift_trend,
            topology_volatility: self.topology_volatility_ema,
            surgery_rate,
            surgery_total: self.surgery_events as f64,
            baseline_ready: if baseline_ready { 1.0 } else { 0.0 },
            baseline_drift,
            level_shift,
            scale_shift,
            psi,
            embedding_shift,
            hrm_score,
            mesh_coherence: self.mesh_coherence,
            persistent_genus: self.persistent_genus,
            data_plasticity: self.data_plasticity,
        }
    }

    pub fn baseline_snapshot(&self) -> BaselineSnapshot {
        let b = &self.baseline;
        BaselineSnapshot {
            target_windows: b.target_windows,
            windows_seen: b.windows_seen,
            samples: b.samples.clone(),
            emb_sum: b.emb_sum.clone(),
            emb_count: b.emb_count,
            ready: b.ready,
            mean: b.mean,
            std: b.std,
            scale: b.scale,
            bins: b.bins.to_vec(),
            ref_n: b.ref_n,
            embedding: b.embedding.clone(),
        }
    }

    pub fn restore_baseline(&mut self, snap: BaselineSnapshot) -> Result<(), String> {
        if snap.bins.len() != 8 {
            return Err("baseline bins must have length 8".to_string());
        }
        if snap.ready && !(snap.scale.is_finite() && snap.scale > 0.0) {
            return Err("baseline scale must be positive".to_string());
        }
        let mut bins = [0.0_f64; 8];
        bins.copy_from_slice(&snap.bins);
        self.baseline = Baseline {
            target_windows: snap.target_windows.max(1),
            windows_seen: snap.windows_seen,
            samples: snap.samples.into_iter().take(BASELINE_MAX_SAMPLES).collect(),
            emb_sum: snap.emb_sum,
            emb_count: snap.emb_count,
            ready: snap.ready,
            mean: snap.mean,
            std: snap.std,
            scale: snap.scale,
            bins,
            ref_n: snap.ref_n,
            embedding: snap.embedding,
        };
        Ok(())
    }

    pub fn reset_baseline(&mut self) {
        let target = self.baseline.target_windows;
        self.baseline = Baseline::new(target);
    }

    fn make_initial_complex(&mut self) {
        let nx = self.nx;
        let ny = self.ny;

        self.vertices.clear();
        self.faces.clear();
        self.edges.clear();

        for j in 0..ny {
            let y = -3.0 + (6.0 * j as f64) / ((ny - 1) as f64);
            for i in 0..nx {
                let x = -3.0 + (6.0 * i as f64) / ((nx - 1) as f64);
                self.vertices.push([x, y]);
            }
        }

        let idx = |i: usize, j: usize| -> usize { j * nx + i };
        for j in 0..(ny - 1) {
            for i in 0..(nx - 1) {
                let a = idx(i, j);
                let b = idx(i + 1, j);
                let c = idx(i, j + 1);
                let d = idx(i + 1, j + 1);

                self.create_face(a, b, d);
                self.create_face(a, d, c);
            }
        }

        self.rebuild_edges();
    }

    fn initialize_fields(&mut self) {
        let n_vertices = self.vertices.len();
        self.phi = vec![vec![0.0; n_vertices]; self.n_fields];

        for n in 0..self.n_fields {
            let k = (n + 1) as f64;
            for i in 0..n_vertices {
                let x = self.vertices[i][0];
                let y = self.vertices[i][1];
                let noise = 0.05 * self.rand_sym();
                self.phi[n][i] =
                    0.25 * (k * x / 3.0).sin() * (((k + 1.0) * y) / 4.0).cos() + noise;
            }
        }
    }

    fn step(&mut self, dt: f64, local_step: u64, target24: &[f64; 24], emb_mean: f64, emb_energy: f64) {
        let n_vertices = self.vertices.len();
        if n_vertices == 0 {
            return;
        }

        let mean_field = self.mean_field();
        let resonance = self.resonant_forcing();
        let symbolic = self.symbolic_forcing();

        let mut new_phi = self.phi.clone();

        for n in 0..self.n_fields {
            let field = &self.phi[n];
            let l_field = self.laplacian_apply(field);
            let l2_field = self.laplacian_apply(&l_field);

            for i in 0..n_vertices {
                let lap = -l_field[i];
                let reaction = match n {
                    0 => field[i] - field[i].powi(3),
                    1 => field[i].sin() + 0.1 * field[i].powi(3),
                    2 => field[i] * (1.0 - field[i] * field[i]),
                    3 => -0.2 * field[i].powi(5),
                    4 => field[i] * (field[i].abs() + 1e-3).ln(),
                    5 => field[i].powi(3) * lap,
                    6 => -0.01 * l2_field[i],
                    7 => 0.1 * field[i].clamp(-1.5, 1.5).sinh(),
                    8 => field[i].powi(2) * lap,
                    _ => -0.005 * l2_field[i],
                };

                let coupling = 0.05 * resonance[i] * (mean_field[i] - field[i]);
                let forcing = 0.05 * symbolic[i] + 0.02 * emb_mean.tanh() + 0.01 * emb_energy.tanh();

                new_phi[n][i] = (new_phi[n][i] + dt * (0.08 * lap + 0.35 * reaction + coupling + forcing))
                    .clamp(-3.0, 3.0);
            }
        }

        self.phi = new_phi;

        let field_avg = self
            .phi
            .iter()
            .flat_map(|f| f.iter())
            .copied()
            .sum::<f64>()
            / ((self.n_fields * n_vertices).max(1) as f64);

        let field_var = self
            .phi
            .iter()
            .flat_map(|f| f.iter())
            .map(|v| {
                let d = *v - field_avg;
                d * d
            })
            .sum::<f64>()
            / ((self.n_fields * n_vertices).max(1) as f64);
        let field_std = field_var.sqrt();

        let old = self.state_vec;
        for i in 0..24 {
            let prev = old[(i + 23) % 24];
            let curr = old[i];
            let next = old[(i + 1) % 24];
            let ring_coupling = 0.5 * (prev + next) - curr;

            let phase = (self.tick as f64) * 0.02 + (i as f64) * 0.31 + (self.seed as f64 * 0.001);
            let resonance_drive = (0.6 * phase.sin() + 0.4 * phase.cos()).clamp(-1.0, 1.0);
            let target_drive = target24[i];

            self.state_vec[i] = (curr
                + 0.013 * field_avg
                + 0.006 * field_std * (i as f64).sin()
                + 0.11 * (target_drive - curr)
                + 0.07 * ring_coupling
                + 0.03 * resonance_drive)
                .clamp(-1.0, 1.0);
        }

        let stress = self.stress();
        // HRM expansion: compute local innovation for adaptive surgery
        let local_innovation = self.state_vec.iter()
            .zip(target24.iter())
            .map(|(s, t)| (s - t).abs())
            .sum::<f64>() / 24.0;
        self.adaptive_surgery(local_step, &stress, local_innovation);

        self.tick = self.tick.wrapping_add(1);
    }

    fn topology_surgery(&mut self, local_step: u64, stress: &[f64]) {
        if stress.is_empty() {
            return;
        }

        let avg_stress = stress.iter().sum::<f64>() / stress.len() as f64;
        let max_stress = stress.iter().copied().fold(0.0_f64, f64::max);

        if local_step % 20 == 0 {
            self.surgery_trials += 1;
            if self.edge_flip() {
                self.surgery_events += 1;
            }
        }

        if local_step % 60 == 0 && max_stress > 2.5 * avg_stress {
            self.surgery_trials += 1;
            if self.hole_create() {
                self.surgery_events += 1;
            }
        }

        if local_step % 90 == 0 {
            self.surgery_trials += 1;
            if self.hole_close() {
                self.surgery_events += 1;
            }
        }

        if local_step % 120 == 0 {
            if self.genus() < 12.0 {
                self.surgery_trials += 1;
                if self.handle_insert() {
                    self.surgery_events += 1;
                }
            } else {
                self.surgery_trials += 1;
                if self.handle_collapse() {
                    self.surgery_events += 1;
                }
            }
        }

        if local_step % 200 == 0 {
            self.surgery_trials += 1;
            if self.bridge_insert() {
                self.surgery_events += 1;
            }
        }

        if local_step % 300 == 0 {
            self.surgery_trials += 1;
            if self.bridge_delete() {
                self.surgery_events += 1;
            }
        }

        if local_step % 420 == 0 {
            self.surgery_trials += 1;
            if self.face_merge() {
                self.surgery_events += 1;
            }
        }
    }

    /// HRM EXPANSION: Couple mesh edge weights to input data autocorrelation structure.
    /// High autocorrelation at a given lag strengthens corresponding mesh edges;
    /// low autocorrelation weakens them. This makes the mesh topology reflect
    /// input structure instead of evolving independently.
    fn couple_mesh_to_data(&mut self, metrics: &[f64]) {
        if metrics.len() < 4 || self.edges.is_empty() {
            return;
        }
        let n = metrics.len() as f64;
        let mean = metrics.iter().sum::<f64>() / n;
        let var = metrics.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / n;
        if var < 1e-12 {
            return;
        }
        // Compute autocorrelation at lags 1..8
        let mut autocorr = [0.0_f64; 8];
        for lag in 1..=8 {
            let mut num = 0.0;
            let mut count = 0;
            for i in 0..metrics.len().saturating_sub(lag) {
                num += (metrics[i] - mean) * (metrics[i + lag] - mean);
                count += 1;
            }
            autocorr[lag - 1] = if count > 0 { (num / count as f64) / var } else { 0.0 };
        }
        // Map mesh edges to autocorrelation lags by edge index
        let edges: Vec<(usize, usize)> = self.edges.iter().copied().collect();
        let mut total_coupling = 0.0;
        let mut count = 0;
        for (idx, edge) in edges.iter().enumerate() {
            let lag = (idx % 8) + 1;
            let ac = autocorr[lag - 1].clamp(-1.0, 1.0);
            // Strong positive/negative autocorrelation → strong coupling
            // Near-zero autocorrelation → weak coupling (decoupled)
            let coupling = (0.5 + 0.5 * ac.abs()).clamp(0.5, 1.5);
            self.edge_coupling.insert(*edge, coupling);
            total_coupling += coupling;
            count += 1;
        }
        // Mesh coherence: how strongly the mesh is coupled to data on average
        // High coherence = mesh structure reflects input; low = decoupled/random
        if count > 0 {
            let avg_coupling = total_coupling / count as f64;
            // Coherence is high when couplings are diverse (not all 1.0)
            let var_coupling = edges.iter()
                .map(|e| {
                    let c = self.edge_coupling.get(e).copied().unwrap_or(1.0);
                    (c - avg_coupling).powi(2)
                })
                .sum::<f64>() / count as f64;
            self.mesh_coherence = (var_coupling.sqrt() * 2.0).clamp(0.0, 1.0);
        }
    }

    /// HRM EXPANSION: Adaptive surgery driven by drift signals, not fixed schedules.
    /// When innovation is high (state not matching target), increase plasticity.
    /// When stable, consolidate (fewer mutations).
    fn adaptive_surgery(&mut self, local_step: u64, stress: &[f64], innovation: f64) {
        if stress.is_empty() {
            return;
        }
        // Plasticity: high when innovation is high, low when stable
        // innovation ∈ [0, ~2], map to plasticity ∈ [0.1, 1.0]
        self.data_plasticity = (0.1 + 0.9 * (innovation / 2.0).clamp(0.0, 1.0)).clamp(0.1, 1.0);

        let avg_stress = stress.iter().sum::<f64>() / stress.len() as f64;
        let max_stress = stress.iter().copied().fold(0.0_f64, f64::max);

        // Use plasticity-modulated probabilistic surgery instead of fixed schedules
        let p_base = self.data_plasticity;

        // Edge flips: probability scales with plasticity
        if self.rand_unit() < p_base * 0.15 {
            self.surgery_trials += 1;
            if self.edge_flip() {
                self.surgery_events += 1;
            }
        }
        // Hole creation: only under high stress AND high plasticity
        if max_stress > 2.5 * avg_stress && self.rand_unit() < p_base * 0.08 {
            self.surgery_trials += 1;
            if self.hole_create() {
                self.surgery_events += 1;
            }
        }
        // Hole closing: consolidates when stable (low plasticity)
        if self.rand_unit() < (1.0 - p_base) * 0.05 {
            self.surgery_trials += 1;
            if self.hole_close() {
                self.surgery_events += 1;
            }
        }
        // Handle operations: rare, plasticity-modulated
        if self.rand_unit() < p_base * 0.03 {
            self.surgery_trials += 1;
            if self.genus() < 12.0 {
                if self.handle_insert() {
                    self.surgery_events += 1;
                }
            } else if self.handle_collapse() {
                self.surgery_events += 1;
            }
        }
        // Update persistent genus (topological memory)
        let current_genus = self.genus();
        self.persistent_genus = 0.95 * self.persistent_genus + 0.05 * current_genus;

        // Keep original scheduled surgery as fallback for compatibility
        self.topology_surgery(local_step, stress);
    }

    /// HRM EXPANSION: Compute data-aware topology pressure incorporating
    /// mesh coherence and persistent topological features.
    fn expanded_topology_pressure(&self) -> f64 {
        let genus = self.genus();
        let (_, beta1) = self.betti_numbers();
        let stress_now = self.stress();
        let stress_level = if stress_now.is_empty() {
            0.0
        } else {
            stress_now.iter().sum::<f64>() / stress_now.len() as f64
        };
        // Base pressure from current topology
        let base = ((genus / 12.0) + (beta1 / 8.0) + (stress_level / 3.0).tanh()).clamp(0.0, 1.0);
        // Persistent pressure from topological memory (stable handles/holes)
        let persistent = (self.persistent_genus / 12.0).clamp(0.0, 1.0);
        // Coherence-weighted: high coherence amplifies, low coherence dampens
        // This ensures the mesh only contributes meaningfully when it's data-coupled
        let coherence_weight = 0.5 + 0.5 * self.mesh_coherence;
        ((base * 0.7 + persistent * 0.3) * coherence_weight).clamp(0.0, 1.0)
    }

    fn rand_unit(&mut self) -> f64 {
        // xorshift64 PRNG for adaptive surgery probabilities
        self.rng_state ^= self.rng_state << 13;
        self.rng_state ^= self.rng_state >> 7;
        self.rng_state ^= self.rng_state << 17;
        (self.rng_state as f64) / (u64::MAX as f64)
    }

    fn energy(&self) -> f64 {
        if self.vertices.is_empty() || self.phi.is_empty() {
            return 0.0;
        }

        let mut total = 0.0;
        for field in &self.phi {
            let l_field = self.laplacian_apply(field);
            let grad = field
                .iter()
                .zip(l_field.iter())
                .map(|(f, lf)| f * lf)
                .sum::<f64>();

            let potential = field
                .iter()
                .map(|f| -0.5 * f * f + 0.25 * f.powi(4))
                .sum::<f64>()
                / (field.len().max(1) as f64);

            total += 0.001 * grad + potential;
        }
        total / (self.n_fields.max(1) as f64)
    }

    fn laplacian_apply(&self, values: &[f64]) -> Vec<f64> {
        let n = self.vertices.len();
        let mut out = vec![0.0_f64; n];
        if n == 0 || self.edges.is_empty() {
            return out;
        }

        let mut lengths = Vec::with_capacity(self.edges.len());
        for &(i, j) in &self.edges {
            lengths.push(self.distance(i, j));
        }
        lengths.sort_by(|a, b| a.total_cmp(b));
        let median = lengths[lengths.len() / 2] + 1e-8;

        for &(i, j) in &self.edges {
            let d = self.distance(i, j);
            if d < 0.2 * median {
                continue;
            }

            let w = (-d / median).exp();
            let dv = values[i] - values[j];
            out[i] += w * dv;
            out[j] -= w * dv;
        }
        out
    }

    fn stress(&self) -> Vec<f64> {
        let mean = self.mean_field();
        self.laplacian_apply(&mean).into_iter().map(|v| v.abs()).collect()
    }

    fn mean_field(&self) -> Vec<f64> {
        let n = self.vertices.len();
        let mut out = vec![0.0_f64; n];
        if self.n_fields == 0 {
            return out;
        }

        for field in &self.phi {
            for i in 0..n {
                out[i] += field[i];
            }
        }
        for v in &mut out {
            *v /= self.n_fields as f64;
        }
        out
    }

    fn symbolic_forcing(&self) -> Vec<f64> {
        let mut out = vec![0.0_f64; self.vertices.len()];
        for (i, v) in self.vertices.iter().enumerate() {
            let x = v[0];
            let y = v[1];

            let ix = (((x + 3.0) / 6.0) * 4.0).floor().clamp(0.0, 3.0) as usize;
            let iy = (((y + 3.0) / 6.0) * 6.0).floor().clamp(0.0, 5.0) as usize;
            let idx = ix * 6 + iy;

            out[i] = (0.1 * self.state_vec[idx]).sin();
        }
        out
    }

    fn resonant_forcing(&self) -> Vec<f64> {
        let mut out = vec![0.0_f64; self.vertices.len()];
        for (i, v) in self.vertices.iter().enumerate() {
            let x = v[0];
            let y = v[1];
            let theta = y.atan2(x);
            let r = (x * x + y * y).sqrt();
            out[i] = (12.0 * theta).cos() * (4.0 * r).sin();
        }
        out
    }

    fn euler_characteristic(&self) -> f64 {
        (self.vertices.len() as f64) - (self.edges.len() as f64) + (self.faces.len() as f64)
    }

    fn graph_components(&self) -> usize {
        let n = self.vertices.len();
        if n == 0 {
            return 0;
        }

        let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
        for &(i, j) in &self.edges {
            adj[i].push(j);
            adj[j].push(i);
        }

        let mut visited = vec![false; n];
        let mut components = 0usize;

        for start in 0..n {
            if visited[start] {
                continue;
            }
            components += 1;
            let mut q = VecDeque::new();
            q.push_back(start);
            visited[start] = true;

            while let Some(u) = q.pop_front() {
                for &v in &adj[u] {
                    if !visited[v] {
                        visited[v] = true;
                        q.push_back(v);
                    }
                }
            }
        }

        components
    }

    fn betti_numbers(&self) -> (f64, f64) {
        let v = self.vertices.len() as f64;
        let e = self.edges.len() as f64;
        let f = self.faces.len() as f64;
        let beta0 = self.graph_components() as f64;

        let cycle_rank = (e - v + beta0).max(0.0);
        let rank_b2 = f.min(cycle_rank);
        let beta1 = (cycle_rank - rank_b2).max(0.0);
        (beta0, beta1)
    }

    fn genus(&self) -> f64 {
        ((2.0 - self.euler_characteristic()) / 2.0).max(0.0)
    }

    fn edge_face_map(&self) -> BTreeMap<(usize, usize), Vec<[usize; 3]>> {
        let mut mp: BTreeMap<(usize, usize), Vec<[usize; 3]>> = BTreeMap::new();
        for &f in &self.faces {
            let a = f[0];
            let b = f[1];
            let c = f[2];
            for e in [self.edge(a, b), self.edge(b, c), self.edge(a, c)] {
                mp.entry(e).or_default().push(f);
            }
        }
        mp
    }

    fn boundary_edges(&self) -> Vec<(usize, usize)> {
        self.edge_face_map()
            .into_iter()
            .filter_map(|(e, fs)| if fs.len() == 1 { Some(e) } else { None })
            .collect()
    }

    fn edge_flip(&mut self) -> bool {
        let mp = self.edge_face_map();
        let candidates: Vec<((usize, usize), Vec<[usize; 3]>)> = mp
            .into_iter()
            .filter(|(_, fs)| fs.len() == 2)
            .collect();

        if candidates.is_empty() {
            return false;
        }

        let idx = self.rand_index(candidates.len());
        let (shared_edge, fs) = &candidates[idx];
        let f1 = fs[0];
        let f2 = fs[1];
        let shared = [shared_edge.0, shared_edge.1];

        let opp1: Vec<usize> = f1.iter().copied().filter(|v| *v != shared[0] && *v != shared[1]).collect();
        let opp2: Vec<usize> = f2.iter().copied().filter(|v| *v != shared[0] && *v != shared[1]).collect();

        if opp1.len() != 1 || opp2.len() != 1 {
            return false;
        }

        let u = opp1[0];
        let v = opp2[0];
        if u == v || self.edges.contains(&self.edge(u, v)) {
            return false;
        }

        self.faces.remove(&f1);
        self.faces.remove(&f2);

        self.create_face(u, v, shared[0]);
        self.create_face(u, v, shared[1]);
        self.rebuild_edges();
        true
    }

    fn face_merge(&mut self) -> bool {
        if self.faces.is_empty() {
            return false;
        }

        let idx = self.rand_index(self.faces.len());
        let victim = *self.faces.iter().nth(idx).unwrap_or(&[0, 0, 0]);
        if victim[0] == victim[1] {
            return false;
        }
        self.faces.remove(&victim);
        self.rebuild_edges();
        true
    }

    fn bridge_insert(&mut self) -> bool {
        let n = self.vertices.len();
        if n < 2 {
            return false;
        }

        for _ in 0..50 {
            let (i, j) = self.rand_pair(n);
            if self.distance(i, j) > 3.0 {
                let e = self.edge(i, j);
                if !self.edges.contains(&e) {
                    self.edges.insert(e);
                    return true;
                }
            }
        }
        false
    }

    fn bridge_delete(&mut self) -> bool {
        if self.edges.is_empty() {
            return false;
        }

        let mut scored: Vec<(f64, (usize, usize))> = self
            .edges
            .iter()
            .map(|&(i, j)| (self.distance(i, j), (i, j)))
            .collect();
        scored.sort_by(|a, b| b.0.total_cmp(&a.0));

        if let Some((_, e)) = scored.first() {
            self.delete_edge(e.0, e.1);
            return true;
        }
        false
    }

    fn hole_create(&mut self) -> bool {
        if self.faces.is_empty() || self.vertices.is_empty() {
            return false;
        }

        let idx = self.rand_index(self.vertices.len());
        let center = self.vertices[idx];
        let mut scored: Vec<(f64, [usize; 3])> = self
            .faces
            .iter()
            .map(|&f| {
                let a = self.vertices[f[0]];
                let b = self.vertices[f[1]];
                let c = self.vertices[f[2]];
                let cx = (a[0] + b[0] + c[0]) / 3.0;
                let cy = (a[1] + b[1] + c[1]) / 3.0;
                let d = ((cx - center[0]).powi(2) + (cy - center[1]).powi(2)).sqrt();
                (d, f)
            })
            .collect();
        scored.sort_by(|a, b| a.0.total_cmp(&b.0));

        let remove_count = scored.len().min(8);
        for (_, f) in scored.into_iter().take(remove_count) {
            self.faces.remove(&f);
        }
        self.rebuild_edges();
        true
    }

    fn hole_close(&mut self) -> bool {
        let boundary = self.boundary_edges();
        if boundary.len() < 3 {
            return false;
        }

        let mut used = 0usize;
        for &(i, j) in boundary.iter().take(20) {
            let midpoint = [
                0.5 * (self.vertices[i][0] + self.vertices[j][0]),
                0.5 * (self.vertices[i][1] + self.vertices[j][1]),
            ];

            let mut candidates: Vec<(f64, usize)> = (0..self.vertices.len())
                .filter(|k| *k != i && *k != j)
                .map(|k| {
                    let d = ((self.vertices[k][0] - midpoint[0]).powi(2)
                        + (self.vertices[k][1] - midpoint[1]).powi(2))
                    .sqrt();
                    (d, k)
                })
                .collect();
            candidates.sort_by(|a, b| a.0.total_cmp(&b.0));

            for (_, k) in candidates {
                let f = self.face(i, j, k);
                if !self.faces.contains(&f) {
                    self.create_face(i, j, k);
                    used += 1;
                    break;
                }
            }

            if used >= 6 {
                break;
            }
        }

        self.rebuild_edges();
        used > 0
    }

    fn handle_insert(&mut self) -> bool {
        let n = self.vertices.len();
        if n < 4 {
            return false;
        }

        for _ in 0..100 {
            let (i, j) = self.rand_pair(n);
            let (k, l) = self.rand_pair(n);
            if i == k || i == l || j == k || j == l {
                continue;
            }

            if self.distance(i, j) > 3.0 && self.distance(k, l) > 3.0 {
                self.edges.insert(self.edge(i, j));
                self.edges.insert(self.edge(k, l));
                self.create_face(i, j, k);
                self.create_face(j, k, l);
                self.rebuild_edges();
                return true;
            }
        }
        false
    }

    fn handle_collapse(&mut self) -> bool {
        if self.edges.is_empty() {
            return false;
        }

        let mut long_edges: Vec<(f64, (usize, usize))> = self
            .edges
            .iter()
            .filter_map(|&(i, j)| {
                let d = self.distance(i, j);
                if d > 3.0 {
                    Some((d, (i, j)))
                } else {
                    None
                }
            })
            .collect();

        if long_edges.is_empty() {
            return false;
        }

        long_edges.sort_by(|a, b| b.0.total_cmp(&a.0));
        for (_, e) in long_edges.into_iter().take(2) {
            self.delete_edge(e.0, e.1);
        }
        self.rebuild_edges();
        true
    }

    fn create_face(&mut self, i: usize, j: usize, k: usize) {
        if i == j || j == k || i == k {
            return;
        }
        let f = self.face(i, j, k);
        self.faces.insert(f);
        self.edges.insert(self.edge(i, j));
        self.edges.insert(self.edge(j, k));
        self.edges.insert(self.edge(i, k));
    }

    fn delete_edge(&mut self, i: usize, j: usize) {
        let e = self.edge(i, j);
        self.edges.remove(&e);
        let mut to_remove = Vec::new();
        for &f in &self.faces {
            let a = f[0];
            let b = f[1];
            let c = f[2];
            let has_edge = [self.edge(a, b), self.edge(b, c), self.edge(a, c)]
                .into_iter()
                .any(|x| x == e);
            if has_edge {
                to_remove.push(f);
            }
        }
        for f in to_remove {
            self.faces.remove(&f);
        }
    }

    fn rebuild_edges(&mut self) {
        self.edges.clear();
        for &f in &self.faces {
            self.edges.insert(self.edge(f[0], f[1]));
            self.edges.insert(self.edge(f[1], f[2]));
            self.edges.insert(self.edge(f[0], f[2]));
        }
    }

    fn edge(&self, i: usize, j: usize) -> (usize, usize) {
        if i < j {
            (i, j)
        } else {
            (j, i)
        }
    }

    fn face(&self, i: usize, j: usize, k: usize) -> [usize; 3] {
        let mut f = [i, j, k];
        f.sort_unstable();
        f
    }

    fn distance(&self, i: usize, j: usize) -> f64 {
        let dx = self.vertices[i][0] - self.vertices[j][0];
        let dy = self.vertices[i][1] - self.vertices[j][1];
        (dx * dx + dy * dy).sqrt()
    }

    fn sample_24(&self, values: &[f64]) -> [f64; 24] {
        let mut out = [0.0_f64; 24];
        if values.is_empty() {
            return out;
        }

        if values.len() == 1 {
            out.fill(values[0]);
            return out;
        }

        let last = (values.len() - 1) as f64;
        for i in 0..24 {
            let pos = (i as f64) * last / 23.0;
            let lo = pos.floor() as usize;
            let hi = pos.ceil() as usize;
            if lo == hi {
                out[i] = values[lo];
            } else {
                let w = pos - (lo as f64);
                out[i] = values[lo] * (1.0 - w) + values[hi] * w;
            }
        }
        out
    }

    fn rand_u64(&mut self) -> u64 {
        // xorshift64* deterministic PRNG
        let mut x = self.rng_state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.rng_state = x;
        x.wrapping_mul(0x2545F4914F6CDD1D)
    }

    fn rand_f64(&mut self) -> f64 {
        let v = self.rand_u64() >> 11;
        (v as f64) / ((1u64 << 53) as f64)
    }

    fn rand_sym(&mut self) -> f64 {
        2.0 * self.rand_f64() - 1.0
    }

    fn rand_index(&mut self, upper: usize) -> usize {
        if upper <= 1 {
            0
        } else {
            (self.rand_u64() as usize) % upper
        }
    }

    fn rand_pair(&mut self, upper: usize) -> (usize, usize) {
        let i = self.rand_index(upper);
        let mut j = self.rand_index(upper);
        if i == j {
            j = (j + 1) % upper;
        }
        (i, j)
    }
}
