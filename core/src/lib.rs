use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use ripemd::Ripemd160;
use secp256k1::{PublicKey, SecretKey};
use sha2::{Digest, Sha256};

const BATCH_SIZE: u64 = 10_000;

// Utilization throttle: a thread works for about THROTTLE_WINDOW, then sleeps so that the busy
// share of wall time matches utilization_pct. The clock is read only every THROTTLE_CHECK_EVERY
// keys (a power of two), and long sleeps are split so a stop request is noticed quickly.
const THROTTLE_WINDOW: Duration = Duration::from_millis(10);
const THROTTLE_CHECK_EVERY: u64 = 64;
const THROTTLE_SLEEP_STEP: Duration = Duration::from_millis(20);

#[repr(C)]
pub struct PoolConfig {
    compressed_targets: *const u8,
    compressed_count: u32,
    uncompressed_targets: *const u8,
    uncompressed_count: u32,
    script_targets: *const u8,
    script_count: u32,
    start_key: *const u8,
    num_threads: u32,
    utilization_pct: u32,
}

#[repr(C)]
pub struct PoolStats {
    total_guesses: u64,
    total_guess_ns: u64,
    total_check_ns: u64,
}

#[repr(C)]
pub struct FoundResult {
    found: u8,
    private_key: [u8; 32],
    matched_hash: [u8; 20],
}

pub struct PoolInner {
    running: AtomicBool,
    paused: AtomicBool,
    utilization: AtomicU32,
    total_guesses: AtomicU64,
    total_guess_ns: AtomicU64,
    total_check_ns: AtomicU64,
    found: Mutex<Vec<([u8; 32], [u8; 20])>>,
    threads: Mutex<Vec<thread::JoinHandle<()>>>,
}

fn hash160(data: &[u8]) -> [u8; 20] {
    let sha = Sha256::digest(data);
    let ripe = Ripemd160::digest(&sha);
    ripe.into()
}

fn parse_targets(ptr: *const u8, count: u32) -> HashSet<[u8; 20]> {
    let mut set = HashSet::new();
    if ptr.is_null() || count == 0 {
        return set;
    }
    let slice = unsafe { std::slice::from_raw_parts(ptr, count as usize * 20) };
    for chunk in slice.chunks_exact(20) {
        let mut arr = [0u8; 20];
        arr.copy_from_slice(chunk);
        set.insert(arr);
    }
    set
}

fn increment_key(key: &mut [u8; 32], step: usize) {
    let mut carry = step as u64;
    for byte in key.iter_mut().rev() {
        let sum = *byte as u64 + carry;
        *byte = (sum & 0xFF) as u8;
        carry = sum >> 8;
        if carry == 0 {
            break;
        }
    }
}

fn flush(state: &PoolInner, count: u64, guess_ns: u64, check_ns: u64) {
    if count > 0 {
        state.total_guesses.fetch_add(count, Ordering::Relaxed);
        state.total_guess_ns.fetch_add(guess_ns, Ordering::Relaxed);
        state.total_check_ns.fetch_add(check_ns, Ordering::Relaxed);
    }
}

/// Called after a window of work. Sleeps so that the busy share of wall time matches the
/// pool's utilization, then starts a new window.
fn throttle(state: &PoolInner, window_start: &mut Instant) {
    let pct = state.utilization.load(Ordering::Relaxed).clamp(1, 100) as u64;
    if pct < 100 {
        let busy = window_start.elapsed();
        let idle = busy.mul_f64((100 - pct) as f64 / pct as f64);
        let deadline = Instant::now() + idle;
        while state.running.load(Ordering::Relaxed) {
            let now = Instant::now();
            if now >= deadline {
                break;
            }
            thread::sleep((deadline - now).min(THROTTLE_SLEEP_STEP));
        }
    }
    *window_start = Instant::now();
}

fn worker_fn(
    worker_id: usize,
    num_workers: usize,
    start_key: [u8; 32],
    compressed_targets: Arc<HashSet<[u8; 20]>>,
    uncompressed_targets: Arc<HashSet<[u8; 20]>>,
    script_targets: Arc<HashSet<[u8; 20]>>,
    state: Arc<PoolInner>,
) {
    let mut current = start_key;
    increment_key(&mut current, worker_id);

    let has_uncompressed = !uncompressed_targets.is_empty();
    let has_script = !script_targets.is_empty();

    let sk = match SecretKey::from_secret_bytes(current) {
        Ok(sk) => sk,
        Err(_) => {
            increment_key(&mut current, num_workers);
            match SecretKey::from_secret_bytes(current) {
                Ok(sk) => sk,
                Err(_) => return,
            }
        }
    };
    let mut current_pub = PublicKey::from_secret_key(&sk);

    // Precompute step public key: P(num_workers) = num_workers * G
    // Each iteration adds this instead of doing a full scalar multiply
    let step_pub = {
        let mut step_bytes = [0u8; 32];
        step_bytes[24..32].copy_from_slice(&(num_workers as u64).to_be_bytes());
        let step_sk = SecretKey::from_secret_bytes(step_bytes).expect("step key valid");
        PublicKey::from_secret_key(&step_sk)
    };

    let mut local_count = 0u64;
    let mut local_guess_ns = 0u64;
    let mut local_check_ns = 0u64;
    let mut need_advance = false;
    let mut window_start = Instant::now();
    let mut iterations = 0u64;

    while state.running.load(Ordering::Relaxed) {
        if state.paused.load(Ordering::Relaxed) {
            while state.paused.load(Ordering::Relaxed) {
                thread::sleep(Duration::from_millis(50));
                if !state.running.load(Ordering::Relaxed) {
                    flush(&state, local_count, local_guess_ns, local_check_ns);
                    return;
                }
            }
            window_start = Instant::now(); // time spent paused is not work
        }

        let t0 = Instant::now();
        if need_advance {
            match current_pub.combine(&step_pub) {
                Ok(pk) => {
                    current_pub = pk;
                    increment_key(&mut current, num_workers);
                }
                Err(_) => {
                    increment_key(&mut current, num_workers);
                    match SecretKey::from_secret_bytes(current) {
                        Ok(sk) => current_pub = PublicKey::from_secret_key(&sk),
                        Err(_) => continue,
                    }
                }
            }
        }
        need_advance = true;
        let compressed = current_pub.serialize();
        let h160_c = hash160(&compressed);
        let t1 = Instant::now();

        let mut found_it = false;

        if compressed_targets.contains(&h160_c) {
            state.found.lock().unwrap().push((current, h160_c));
            found_it = true;
        }

        if !found_it && has_uncompressed {
            let uncompressed = current_pub.serialize_uncompressed();
            let h160_u = hash160(&uncompressed);
            if uncompressed_targets.contains(&h160_u) {
                state.found.lock().unwrap().push((current, h160_u));
                found_it = true;
            }
        }

        if !found_it && has_script {
            let mut script_data = [0u8; 22];
            script_data[0] = 0x00;
            script_data[1] = 0x14;
            script_data[2..].copy_from_slice(&h160_c);
            let script_hash = hash160(&script_data);
            if script_targets.contains(&script_hash) {
                state.found.lock().unwrap().push((current, script_hash));
            }
        }
        let t2 = Instant::now();

        local_count += 1;
        local_guess_ns += (t1 - t0).as_nanos() as u64;
        local_check_ns += (t2 - t1).as_nanos() as u64;

        if local_count >= BATCH_SIZE {
            flush(&state, local_count, local_guess_ns, local_check_ns);
            local_count = 0;
            local_guess_ns = 0;
            local_check_ns = 0;
        }

        iterations += 1;
        if iterations % THROTTLE_CHECK_EVERY == 0 && window_start.elapsed() >= THROTTLE_WINDOW {
            throttle(&state, &mut window_start);
        }
    }

    flush(&state, local_count, local_guess_ns, local_check_ns);
}

#[no_mangle]
pub extern "C" fn pool_create(config: *const PoolConfig) -> *mut PoolInner {
    if config.is_null() {
        return std::ptr::null_mut();
    }
    let config = unsafe { &*config };

    let compressed = parse_targets(config.compressed_targets, config.compressed_count);
    let uncompressed = parse_targets(config.uncompressed_targets, config.uncompressed_count);
    let script = parse_targets(config.script_targets, config.script_count);

    let mut start_key = [0u8; 32];
    if !config.start_key.is_null() {
        let key_slice = unsafe { std::slice::from_raw_parts(config.start_key, 32) };
        start_key.copy_from_slice(key_slice);
    }

    let inner = Arc::new(PoolInner {
        running: AtomicBool::new(true),
        paused: AtomicBool::new(false),
        utilization: AtomicU32::new(config.utilization_pct.clamp(1, 100)),
        total_guesses: AtomicU64::new(0),
        total_guess_ns: AtomicU64::new(0),
        total_check_ns: AtomicU64::new(0),
        found: Mutex::new(Vec::new()),
        threads: Mutex::new(Vec::new()),
    });

    let compressed = Arc::new(compressed);
    let uncompressed = Arc::new(uncompressed);
    let script = Arc::new(script);
    let num_threads = config.num_threads.max(1) as usize;

    let mut handles = Vec::new();
    for i in 0..num_threads {
        let c = compressed.clone();
        let u = uncompressed.clone();
        let s = script.clone();
        let st = inner.clone();
        handles.push(thread::spawn(move || {
            worker_fn(i, num_threads, start_key, c, u, s, st);
        }));
    }
    *inner.threads.lock().unwrap() = handles;

    Arc::into_raw(inner) as *mut PoolInner
}

#[no_mangle]
pub extern "C" fn pool_pause(pool: *mut PoolInner) {
    if !pool.is_null() {
        unsafe { &*pool }.paused.store(true, Ordering::Relaxed);
    }
}

#[no_mangle]
pub extern "C" fn pool_set_utilization(pool: *mut PoolInner, utilization_pct: u32) {
    if !pool.is_null() {
        unsafe { &*pool }.utilization.store(utilization_pct.clamp(1, 100), Ordering::Relaxed);
    }
}

#[no_mangle]
pub extern "C" fn pool_resume(pool: *mut PoolInner) {
    if !pool.is_null() {
        unsafe { &*pool }.paused.store(false, Ordering::Relaxed);
    }
}

#[no_mangle]
pub extern "C" fn pool_stop(pool: *mut PoolInner) {
    if !pool.is_null() {
        let inner = unsafe { &*pool };
        inner.running.store(false, Ordering::Relaxed);
        inner.paused.store(false, Ordering::Relaxed);
        let mut handles = inner.threads.lock().unwrap();
        for handle in handles.drain(..) {
            let _ = handle.join();
        }
    }
}

#[no_mangle]
pub extern "C" fn pool_get_stats(pool: *const PoolInner) -> PoolStats {
    if pool.is_null() {
        return PoolStats {
            total_guesses: 0,
            total_guess_ns: 0,
            total_check_ns: 0,
        };
    }
    let inner = unsafe { &*pool };
    PoolStats {
        total_guesses: inner.total_guesses.load(Ordering::Relaxed),
        total_guess_ns: inner.total_guess_ns.load(Ordering::Relaxed),
        total_check_ns: inner.total_check_ns.load(Ordering::Relaxed),
    }
}

#[no_mangle]
pub extern "C" fn pool_check_found(pool: *const PoolInner) -> FoundResult {
    if pool.is_null() {
        return FoundResult {
            found: 0,
            private_key: [0; 32],
            matched_hash: [0; 20],
        };
    }
    let inner = unsafe { &*pool };
    let mut found = inner.found.lock().unwrap();
    if let Some((key, hash)) = found.pop() {
        FoundResult {
            found: 1,
            private_key: key,
            matched_hash: hash,
        }
    } else {
        FoundResult {
            found: 0,
            private_key: [0; 32],
            matched_hash: [0; 20],
        }
    }
}

#[no_mangle]
pub extern "C" fn pool_destroy(pool: *mut PoolInner) {
    if !pool.is_null() {
        pool_stop(pool);
        unsafe {
            Arc::from_raw(pool as *const PoolInner);
        }
    }
}
