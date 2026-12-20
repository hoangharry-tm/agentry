# Benchmark playbook (career-portfolio)

Goal: turn a claim into a number the operator can put on his resume and defend, from a run anyone could repeat. Each benchmark
should also make the repo a better portfolio piece (a README "Results" section).

## Scope and honesty
- Only benchmark code the operator owns, public code, or a faithful rebuild he wrote. Never use employer-confidential code or
  data. Never present a rebuild's numbers as the employer's production result.
- The resume wording must match what was measured: "in a k6 load test (100 VUs, 4 vCPU)" is a load-test number, not
  production traffic. Keep the conditions in the evidence README.
- A weak or negative result is still a result. Report it. career-apps then keeps the bullet qualitative.

## Method
1. **Define** the metric and unit, the baseline (before the change, or the naive version) and the change. One variable
   at a time.
2. **Fix the workload:** the same data, input sizes, concurrency and request mix for both runs. Write it down.
3. **Fix the environment:** the same machine, versions and config. Record CPU/RAM/OS/runtime versions. Use the Hermes
   sandbox (2 CPU / 4 GB) when that's enough, and say so. Otherwise write the harness and ask the operator to run it on his Mac.
4. **Warm up**, then run **at least 5 repeats**. Report the median and the spread (min–max or stdev), not one best run.
5. **Use the right statistic:**
   - Latency: p50 / p95 / p99, never just the mean.
   - Throughput: requests/s at a stated concurrency, with the error rate (it must be about 0).
   - Memory: peak RSS (`/usr/bin/time -v`) or heap from pprof. Say which.
   - Build/CI time: `hyperfine --warmup 2`, cold vs warm cache stated.
   - Web: Lighthouse CI, median of 5 runs, device profile stated.
   - Accuracy: a defined eval set with its size, ground truth and metric (precision/recall/F1), with false
     positives/negatives.
6. **Tools:** hyperfine, k6 / oha / wrk, `go test -bench` + benchstat, pytest-benchmark, pprof / py-spy, Lighthouse CI.

## Deliverable
`/home/hermes/shared/career/evidence/<metric-id>/`:
- `README.md`: claim, method, environment, exact commands, results table, limitations, and **resume-ready wording**
  (1 line, XYZ shape).
- The harness/script and raw results (CSV/JSON).
Then complete the card and create a sideways card back to `career-apps` with the path, so it updates the ledger to
`measured`. If the repo is public, propose (as a PR/draft for the operator) adding the results to its README.
