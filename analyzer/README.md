# analyzer — статичний аналіз workflow (P2, RQ1–RQ2)

`analyze_workflows.py` (0.2.0) — Python ≥3.9 + PyYAML. Вхід — каталог корпусу від `corpus/collect_provenance.py`.
Модулі етапу 2: `netcache.py` (raw.githubusercontent + git з кешем на диску), `expand.py` (розгортання),
`stage2.py` (п. 2–5 і підсумки); `compare_zizmor.py` — порівняння з zizmor.

```sh
python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50                 # офлайн
python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50 --resolve-refs  # + git ls-remote
python3 analyzer/analyze_workflows.py --file some.yml [--resolve-refs]                        # один файл -> JSON
python3 analyzer/analyze_workflows.py <corpus> --resolve-refs --stage2 --out <corpus>/analysis-s2-<дата>   # етап 2
python3 analyzer/analyze_workflows.py <corpus> --resolve-refs --stage2 --limit-unique 20 --out <dir>           # пілот
python3 analyzer/compare_zizmor.py <corpus> --analysis <corpus>/analysis-s2-<дата>                            # п. 6
python3 -m unittest discover -s analyzer/tests
```

Етап 2 пишіть в **окремий** каталог (`--out`), а не в `analysis/`: `analysis/uses.csv` і `workflows.csv` етапу 1 — ключ ручної валідації (V1).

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

Дві ознаки на рівні job (уточнено за ручною валідацією V1, 28.11.2026):

- **OIDC** — `id-token: write` у job або успадковано з workflow (позначка `oidc`).
- **Публікація в реєстр** (`run` / `uses`): npm, PyPI, Maven, NuGet, crates, JSR, Go-модулі, контейнерні реєстри.
  `run:` — `npm|pnpm|pn|bun|yarn … publish` (з аргументами між), `changeset|lerna publish`, `semantic-release`, `release-it`,
  `--provenance`, `publib-*`, `twine upload`, `uv|poetry|flit|hatch|pdm publish`, `cargo publish`, `mvn … deploy`,
  `gradle … publish*`, `nuget push`, `jsr|deno publish`, `gem push`, `goreleaser`, `vsce|ovsx publish`, `docker push`,
  `docker buildx … --push`; скрипт `*publish*.{js,mjs,cjs,ts,mts,cts,sh}`, якщо `publish` — окреме слово імені і немає
  слів config/plan/check/verify/has/resolve/dry/test/prepare/pre. Пропускаються коментарі, рядки з `--dry-run`, `echo`/`printf`,
  текст у лапках, `--dir publish`, `> publish`, `docs:publish`.
  `uses:` — `js-devtools/npm-publish`, `pypa/gh-action-pypi-publish`, `goreleaser/goreleaser-action`, `changesets/action/publish`,
  назви з `semantic-release|release-it|npm-publish|pypi-publish`; `changesets/action` — лише з `publish:`/`publish-script:`;
  `docker/build-push-action` — лише з `push:` ≠ false.
  Не публікація: документація/pages, деплой, сповіщення, GitHub Release, version-PR.

`publish_job` = комбінація `run|uses` і `oidc`; «привілейований job» (основа `*_in_publish_job`) — будь-яка непорожня.
Каталог `analysis-v1fix-20261128` — перезапуск із цими правилами (ключ V1 `analysis/` не змінено).

## Етап 2 (0.2.0)

Прапорці (`--stage2` = усі): `--expand [--expand-depth 2]`, `--package-json`, `--repo-workflows`, `--check-pins` (потребує `--resolve-refs`), `--run-net`; `--netcache DIR` (типово `<corpus>/netcache`), `--offline` (лише кеш), `--limit-unique N --seed S` / `--only-sha256 a,b|@файл` для пілотів.

Мережа: лише `raw.githubusercontent.com` і `git` до `github.com` (без api.github.com). Кеш: `netcache/raw/<owner>/<repo>/<ref>/<path>` + `netcache/index.jsonl` (url, статус, sha256, `fetched_at`; 404 кешується), `netcache/git-commits/` (`--depth=1 --filter=blob:none`: дерева коміту релізу для `ls-tree`), `netcache/git-refs/` (`--filter=tree:0`: коміти всіх гілок/тегів для `--contains`). У `refs_cache.json` для кожного репозиторію — `fetched_at`. Для тегів і гілок вміст береться на дату завантаження, не на дату релізу.

**П. 1, розгортання.** Рівень 0 — `uses:` релізного workflow; вкладені рівні 1…`--expand-depth`.

| `uses:` | Звідки береться вміст | `expand_resolution` |
| --- | --- | --- |
| `owner/repo[/path]@ref` (action) | `action.yml\|yaml` на ref; тип за `runs.using`: `js`, `composite`, `docker_image`, `docker_file` | `remote` |
| `owner/repo/.github/workflows/x.yml@ref` | файл на ref | `remote` |
| step `./x` | workspace ≈ репозиторій релізу на коміті з provenance (типовий checkout) | `workspace_assumed`; `workspace_uncertain`, якщо в job є checkout з `repository/ref/path` |
| step `$/x` | репозиторій і ref файлу, що містить `uses:` (і в composite, і в reusable) | `self_repo` |
| job `./.github/workflows/x.yml` | той самий репозиторій і коміт, що й файл-викликач | `caller_commit` |

SHA об'єкта анотованого тегу (`@<tag-object-sha>`) розгортається через коміт тегу (raw за тег-об'єктом дає 404). `${{ inputs.x }}` у `with:` (лише точний вираз) підставляється з `with:` викликача або `default` входу. Захист від циклів — стек цілей (`cycle` перевіряється раніше за `depth_limit`).

`expand_status`: `ok` (розгорнуто), `leaf` (js / docker — вкладених `uses:` немає), `depth_limit`, `cycle`, `not_found`, `fetch_error`, `parse_error`, `no_target`, `dynamic`.

Вихід:

- `uses.csv` — колонки етапу 1 без змін + `sha_object`, `action_runs`, `action_image`, `action_image_class`, `action_meta_status`, `expand_status`, `expand_children`, `expand_resolution`, `cache_mode_s2`, `cache_detail_s2`, `cache_resolved_by`, `pin_reachability`.
- `uses_nested.csv` — ті самі колонки + `depth`, `nested_job`, `parent_raw`, `parent_line`, `root_line`, `chain`, `source_file` (`owner/repo@ref:path`), `via` (`composite` / `reusable_workflow`), `resolution`, `under_sha_pin` (предок — віддалений action/workflow за SHA), `under_mutable`. `job` — job релізного workflow; `publish_job` — успадковується від нього або від вкладеного job reusable workflow (`nested_run` — publish-команда знайдена у вкладеному composite).
- `workflows.csv` — колонки етапу 1 + `exp_*`, `nested_*`, `tot_*` (рівень 0 + вкладені), `actions_*`, `pkg_manager*`, `repo_*`, `rq2_*`, `runnet_*`.
- `summary.json` → `stage2`: частки на пакет і на унікальний workflow (`workflow_sha256`; також `unique_repo_commit_path`), розподіли, `snapshot` (діапазон `fetched_at`), `raw_fetch`.

**П. 2, інші workflow репозиторію** (`repo_workflows.csv`): `.github/workflows/*.y(a)ml` на коміті релізу (`ls-tree`), кожен розібрано й розгорнуто тими самими правилами; тригери, `untrusted` (`pull_request_target`, `workflow_run`), `pull_request`, запис кешу (`cache_write_definite`: explicit / default_on / save_only, крім `actions/cache/restore`; `cache_write_possible`). `rq2_shared_cache_definite` — інший workflow з ненадійним тригером (виконується в контексті base-гілки) пише кеш, а релізний workflow кеш читає (definite). `pull_request`-кеш (область `refs/pull/N/merge`) не спільний із base — лише `repo_pr_cache_write`.

**П. 3, кеш.** `cache_mode` лишається як в етапі 1; уточнення — у `cache_mode_s2`:
- setup-node ≥ v5 без `cache:` (`conditional`): авто-кеш **лише** якщо `packageManager` або `devEngines.packageManager` у кореневому `package.json` на коміті = npm (README actions/setup-node, перевірено 28.11.2026) → `default_on`, інакше вимкнено;
- setup-bun: `no-cache` (default false) — кешується **бінарник bun** → `default_on` (деталь «bun executable»);
- setup-uv: `enable-cache` з action.yml на ref; `auto` — вимкнено для release, tag push, `pull_request_target`, `workflow_run`;
- actions без власного правила: вхід `cache` / `use-cache` / `enable-cache` / `cache-enabled` з default true або `no-cache` з default false в action.yml на ref → `default_on` (`cache_resolved_by = action.yml generic`; напр. setup-rust-toolchain, mise-action, setup-zig, pnpm/setup).

**П. 4, досяжність SHA** (`pins_reachability.csv`) для `pin_check` ∈ {untagged, other_tag}: `on_branch` / `tag_only` (коміт у історії гілок/тегів) або `unreachable_fetchable` (поза refs, але GitHub віддає за SHA: коміт з форку — impostor — або зниклий після force-push; без API не розрізнити) / `not_found`. `pin_check` 0.2.0: SHA тег-об'єкта порівнюється з об'єктами тегів (`sha_object = tag_object`); у 0.1.0 такі SHA мали `untagged`.

**П. 5, мережеві завантаження в `run:`** (`run_net.csv`; релізний workflow + розгорнуті composite і reusable): `curl_pipe_shell`, `curl_wget`, `npx_unversioned` (`npx_local_dep`, якщо пакет є в deps/devDeps `package.json` — не рахується), `dlx_unversioned`, `global_install_unversioned`, `npm_install_not_ci`, `yarn_install_unfrozen`, `pnpm_no_frozen`, `pip_install_unpinned`, `go_install_latest`, `git_clone`. Регулярні вирази, без виконання shell.

**П. 6, zizmor** (`compare_zizmor.py`): `zizmor --offline` з політикою `unpinned-uses: "*": hash-pin` на одному файлі на `workflow_sha256`; зіставлення на рівні `uses:` (рядок) і workflow → `zizmor_findings.csv`, `zizmor_compare.json`. zizmor офлайн не розгортає composite/reusable, тож порівнюється рівень 0.

## Обмеження

- `./` у step розв'язується як репозиторій релізу на коміті (типовий checkout); якщо checkout інший — позначка `workspace_uncertain`, вміст усе одно з коміту релізу.
- Вміст за тегом/гілкою — на дату `fetched_at`, не на дату релізу; для SHA — точний.
- Глибина розгортання обмежена (`depth_limit` рахується окремо).
- `cache-poisoning`-ризик RQ2 — структурний (хто пише / хто читає), без звірки ключів кешу.
