# Step 0 (P2 RQ3): GitHub Actions workflow lockfiles in the corpus

Offline scan of build commits from `analysis-s2-v022-20261205` for `.github/workflows/actions.lock`
(trees from `netcache-20261128/git-commits`, `git ls-tree`; analyzer/ and existing results/ untouched).

```
R=results/corpus-20261124-ecosystems-n5000
python3 lab/lockfiles/scan_lockfiles.py --analysis $R/analysis-s2-v022-20261205 \
    --netcache $R/netcache-20261128 --out results/lockfiles-20261214
# lockfile blobs are not in the netcache (blob:none): fetched by commit from
# raw.githubusercontent.com into results/lockfiles-20261214/raw/, git blob sha1 checked
python3 lab/lockfiles/lockfile_coverage.py results/lockfiles-20261214 $R/analysis-s2-v022-20261205
```
Outputs: `lockfiles_commits.csv`, `lockfiles_packages.csv`, `summary.json`, `lockfile_coverage.csv`,
`coverage_summary.json`, `raw/`.
