# analyzer — статичний аналіз workflow (P2, RQ1–RQ2)

`analyze_workflows.py` — Python ≥3.9 + PyYAML. Вхід — каталог корпусу від `corpus/collect_provenance.py`.

```sh
python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50                 # офлайн
python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50 --resolve-refs  # + git ls-remote
python3 analyzer/analyze_workflows.py --file some.yml [--resolve-refs]                        # один файл -> JSON
python3 -m unittest discover -s analyzer/tests
```

`--resolve-refs` ходить на `github.com` через `git ls-remote` (не api.github.com), кеш — `analysis/refs_cache.json`.

## Вихід (`<corpus>/analysis/`)

- `uses.csv` — рядок на кожен `uses:` (крок або виклик reusable workflow на рівні job): файл/job/рядок, клас ref, коментар-версія, кеш, чи job публікує.
- `workflows.csv` — рядок на workflow: лічильники класів, незакріплені (усього / third-party / у publish-job), кеш, тригери.
- `summary.json` — розподіли й частки workflow.

## Класифікація `uses:` (`ref_class`)

| Клас | Як визначається | Закріплений |
| --- | --- | --- |
| `sha` | 40 hex | так |
| `tag` / `branch` | евристика (`v1.2`, `main`…), з `--resolve-refs` — точно | ні |
| `tag_and_branch`, `ref_not_found`, `unknown`, `sha_short`, `missing_ref` | крайові випадки | ні |
| `local` | `./…` (action або reusable workflow) — засвідчений через `gitCommit`, але вміст не розгорнуто | так* |
| `docker_digest` / `docker_tag` | `docker://…@sha256:` / інакше | так / ні |
| `dynamic` | `${{ }}` у `uses` | ні |

`pin_check` для SHA з коментарем `# vX` (лише з `--resolve-refs`): `exact`, `moved` (major-тег зсунувся, SHA — старіша версія тієї ж лінії), `other_tag`, `untagged` (перевіряти вручну: можливий impostor commit), `no_comment`.

## Кеш (`cache_mode`)

`explicit` (`actions/cache[/restore]`, `Swatinem/rust-cache`, `cache:` / `bundler-cache:` тощо), `default_on` (`setup-go` ≥ v4), `conditional` (`setup-node` ≥ v5 без `cache:` — авто-кеш npm, якщо в `package.json` є `packageManager`), `default_unverified` (`setup-uv`, `setup-bun` — правило не звірене з документацією), `save_only`, `disabled`, `dynamic`. Підсумки: definite = explicit + default_on; possible = решта.

## Publish-job

Job вважається публікаційним, якщо в `run:` є команда публікації (`npm [stage] publish`, `pnpm/yarn publish`, `changeset publish`, `semantic-release`, `make publish*`, `*publish*.js` …, коментарі shell ігноруються) або action публікації, **або** job має `id-token: write` (явно чи з workflow-рівня) — OIDC потрібен для provenance. Позначка в `publish_job`: `run`, `uses`, `oidc` або комбінація.

## Обмеження етапу 1 (далі)

- Composite actions і reusable workflow (локальні та віддалені) не розгорнуто → `needs_expansion`.
- `pull_request_target` / `workflow_run` перевіряються лише в самому релізному workflow; інші workflow репозиторію ще не завантажуються.
- `conditional` для setup-node розв'язується завантаженням `package.json` на коміті (raw.githubusercontent).
- Мережеві завантаження в `run:` — ще не реалізовано.
