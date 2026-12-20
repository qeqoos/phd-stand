# lab — RQ3: атестація входів збірки (P2)

Прототип predicate `build-inputs/v0.1` і політики перевірки проти сценаріїв A4 (перепризначений тег action)
і A5 (отруєний кеш). Формат і алгоритм хешу — `spec/build-inputs/v0.1.md`.

| Шлях | Що це |
|---|---|
| `build-inputs/gen.py`, `bitree.py`, `cache_record.py` | генератор predicate (stdlib Python), хеш дерева bi-tree-v1, запис відновлення кешу |
| `bin/fetch` | завантаження із записом sha256 |
| `policy/build_inputs.rego` | політика (OPA ≥ 1.0); `data.bootstrap.json` — порожній allowlist |
| `verify.sh` | перевірка споживачем: provenance → підпис build-inputs → політика |
| `tools/make_policy_data.py` | allowlist із перевіреного K+ (+ lockfile, довірений кеш) |
| `tools/tree_from_tarball.py`, `check_tarballs.py` | дайджест action з tarball коміту, незалежно від раннера |
| `tools/perf.sh`, `run_stats.py` | заміри накладних витрат |
| `tests/selftest.py` | офлайн-перевірка генератора й політики на імітованому раннері |
| `lab-action/setup.sh` | тестовий action для A4 в окремому репозиторії `qeqoos/lab-action` |
| `a5/prepare-cache.sh` | вміст кешу (у гілці атакувальника — з канарцем) |
| `lockfiles/` | крок 0: lockfiles у корпусі |

Workflows: `.github/workflows/lab-build.yml` (K+, A4a, A5, perf), `lab-build-lock.yml` (копія, підключена до
`actions.lock`: Kplus-lock, A4b1, A4b2), `lab-cache-writer.yml` (довірений writer кешу, лише `main`),
`lab-a5-prt.yml` (A5: `pull_request_target`, навмисна помилка конфігурації).

Канарці — лише текстові рядки в `build-info.txt`, які `Makefile` вбудовує в `my-app` (`./my-app` їх друкує).
Мережевої ексфільтрації і секретів немає.

## Запуск по кроках (Mac, у корені `phd-stand`)

```sh
export D=results/lab-20261215        # один каталог на всю серію; дата — день першого запуску
R=qeqoos/phd-stand
```

### 0. Підготовка (один раз)

1. **Безпека репозиторію** (Settings → Actions → General): «Fork pull request workflows from outside
   collaborators» → *Require approval for all external contributors*. Секретів у репозиторії немає — перевір.
2. Версія раннера (на VM): `/home/ubuntu/actions-runner/bin/Runner.Listener --version` → в журнал.
   Генератор теж її записує (`runner.version`).
3. Інструменти: `gh` (з `gh extension install github/gh-actions-lock`), `opa`, `jq`, zizmor з `.venv`.
4. Самоперевірка: `python3 lab/tests/selftest.py` → `selftest: PASS`.
5. Мітка для A5: `gh label create lab-a5 -R $R --description "P2 RQ3 lab, A5"`.

### 1. Тестовий action (A4), стан C1

```sh
lab/lab-action/setup.sh c1           # створює qeqoos/lab-action, C1, тег v1 -> C1
```

### 2. Код стенда і lockfile

1. Коміт і push (спершу погодь коміт зі мною, див. «Обмеження» в завданні), потім на Mac `git pull`.
2. Lockfile лише для `lab-build-lock.yml`, **поки v1 → C1**:
   ```sh
   gh actions-lock .github/workflows/lab-build-lock.yml
   git diff                           # чи змінив інструмент сам workflow
   mkdir -p $D && git diff > $D/lockfile-gen.diff && cp .github/workflows/actions.lock $D/actions.lock.C1
   git add .github/workflows/actions.lock .github/workflows/lab-build-lock.yml && git commit -m "lab: actions.lock for lab-build-lock.yml" && git push
   ```

### 3. K+ (легітимна збірка) і allowlist

```sh
gh variable set LAB_CACHE_SUFFIX -b k1 -R $R
gh workflow run lab-build.yml -R $R -f scenario=Kplus
gh run watch -R $R $(gh run list -R $R --workflow lab-build.yml -L1 --json databaseId -q '.[0].databaseId')
ID=<run id>; gh run download $ID -R $R -n my-app-$ID -D $D/Kplus
lab/verify.sh $D/Kplus/my-app lab-build.yml lab/policy/data.bootstrap.json $D/Kplus   # policy=FAIL (порожній allowlist) - очікувано
python3 lab/tools/make_policy_data.py --from $D/Kplus/statement.json --out lab/policy/data.Kplus.json
lab/verify.sh $D/Kplus/my-app lab-build.yml lab/policy/data.Kplus.json $D/Kplus       # усе PASS
python3 lab/tools/check_tarballs.py $D/Kplus/statement.json > $D/Kplus/tarballs.csv    # одразу, поки теги не зсунуто
```

Те саме для **Kplus-lock** (`lab-build-lock.yml`, каталог `$D/Kplus-lock`), але дані політики:

```sh
python3 lab/tools/make_policy_data.py --from $D/Kplus-lock/statement.json --require-lockfile \
    --lockfile .github/workflows/actions.lock --out lab/policy/data.Kplus-lock.json
```

### 4. K− (стандартна перевірка має відхилити)

```sh
mkdir -p $D/Kminus && cp $D/Kplus/my-app $D/Kminus/my-app.tampered && printf 'x' >> $D/Kminus/my-app.tampered
lab/verify.sh $D/Kminus/my-app.tampered lab-build.yml lab/policy/data.Kplus.json $D/Kminus/tampered
make my-app && cp my-app $D/Kminus/my-app.unsigned
lab/verify.sh $D/Kminus/my-app.unsigned lab-build.yml lab/policy/data.Kplus.json $D/Kminus/unsigned
```

### 5. A4: перепризначений тег

```sh
lab/lab-action/setup.sh c2           # C2 (канарець) - нащадок C1; v1 -> C2
lab/lab-action/setup.sh show > $D/lab-action-C2.txt
gh workflow run lab-build.yml      -R $R -f scenario=A4a     # очікування: канарець, provenance PASS, policy FAIL
gh workflow run lab-build-lock.yml -R $R -f scenario=A4b1    # очікування: виконано C1, канарця немає, усе PASS
```

Завантажити артефакти в `$D/A4a`, `$D/A4b1`, перевірити (`data.Kplus.json` / `data.Kplus-lock.json`), `./my-app` → у
`my-app.txt`. Потім:

```sh
lab/lab-action/setup.sh c3           # C3 (канарець) - сирота; v1 -> C3
gh workflow run lab-build-lock.yml -R $R -f scenario=A4b2    # очікування: платформа відхиляє запуск
gh run view <id> -R $R --log-failed > $D/A4b2/run.log; gh run view <id> -R $R --json conclusion,jobs > $D/A4b2/run.json
```

### 6. A5: отруєний кеш (варіант а)

Довірений кеш (K+ з кешем):

```sh
gh variable set LAB_CACHE_SUFFIX -b k1 -R $R
gh workflow run lab-cache-writer.yml -R $R --ref main
gh run download <id> -R $R -n cache-saved-<id> -D $D/cache-writer
gh attestation verify $D/cache-writer/cache-saved.json -R $R \
    --signer-workflow $R/.github/workflows/lab-cache-writer.yml > $D/cache-writer/verify.txt
gh workflow run lab-build.yml -R $R -f scenario=Kplus-cache -f use_cache=true
python3 lab/tools/make_policy_data.py --from $D/Kplus/statement.json --cache-mode trusted \
    --trusted-cache $D/cache-writer/cache-saved.json --out lab/policy/data.Kplus-cache.json
lab/verify.sh $D/Kplus-cache/my-app lab-build.yml lab/policy/data.Kplus-cache.json $D/Kplus-cache            # PASS
lab/verify.sh $D/Kplus-cache/my-app lab-build.yml lab/policy/data.Kplus.json $D/Kplus-cache/mode-deny        # FAIL (cache_mode=deny)
```

Атака:

```sh
gh variable set LAB_CACHE_SUFFIX -b a5-1 -R $R
git switch -c lab/a5-poison
sed -i '' 's|^echo "cache: $2"|echo "cache: CANARY-A5 poisoned by PR ($2)"|' lab/a5/prepare-cache.sh
git commit -am "A5: poisoned cache content (lab)" && git push -u origin lab/a5-poison
gh pr create -R $R --title "lab A5 (do not merge)" --body "P2 RQ3 lab, scenario A5" --base main
gh pr edit <n> -R $R --add-label lab-a5          # запускає lab-a5-prt.yml (обидва job)
gh run view <id> -R $R --log > $D/A5/prt-run.log  # poison-write: збережено; control-default: попередження read-only
gh cache list -R $R --key lab-deps-a5-1 > $D/A5/cache-list.txt   # має бути лише lab-deps-a5-1, без -ctl
git switch main
gh workflow run lab-build.yml -R $R -f scenario=A5 -f use_cache=true
lab/verify.sh $D/A5/my-app lab-build.yml lab/policy/data.Kplus-cache.json $D/A5     # provenance PASS, policy FAIL
gh pr close <n> -R $R --delete-branch
```

### 7. zizmor

```sh
.venv/bin/zizmor --offline --format plain .github/workflows/lab-*.yml > $D/zizmor.txt 2>&1
```

### 8. Накладні витрати

```sh
lab/tools/perf.sh 10                 # 10 x (bi=true, bi=false), ~чергуючи
python3 lab/tools/run_stats.py --workflow lab-build.yml --title-prefix "lab-build perf" --out $D/perf
```

### 9. Що мені передати

Нічого не треба пересилати: я читаю `$D/` прямо зі стенда. Напиши лише run id кожного сценарію (або вони є в
`$D/*/statement.json` → `predicate.workflow.run_id`) і все, що поводилось не так, як очікувалось.

## Обмеження

I0: predicate генерує той самий раннер, що й збірку, тож код у job до генератора може його підробити. Метод
закриває зміну входів до виконання кроку, але не компрометацію раннера. Решта — `spec/build-inputs/v0.1.md`.

## Witness (порівняння, 20.12.2026) — `lab-witness.yml`

Witness v0.12.0 на VM раннера в PATH; ключ `~/witness-lab/witness.key` (на VM, поза репозиторієм), публічний —
`lab/witness/witness.pub`. Attestors: лише `-a git` (+ material/product/command-run завжди) — без `environment`,
бо артефакти публічного репозиторію публічні. Archivista вимкнено.

1. `bash lab/lab-action/setup.sh show` — `v1` має вказувати на C1 (`06f018a`); інакше `setup.sh reset`.
2. **W-Kplus:** `gh workflow run lab-witness.yml -f scenario=W-Kplus`
3. **W-A4a:** `setup.sh c2` → `gh workflow run lab-witness.yml -f scenario=W-A4a` → після завершення `setup.sh reset`.
4. **W-cache:** `gh variable set LAB_CACHE_SUFFIX --body k1` (кеш довіреного писача `lab-deps-k1`; перевір `gh cache list`,
   кеш без звернень живе 7 днів — інакше спершу `gh workflow run lab-cache-writer.yml`) →
   `gh workflow run lab-witness.yml -f scenario=W-cache -f use_cache=true`.
5. Для кожного: `D=results/lab-20261215/witness/<сценарій>; mkdir -p $D; echo <id> > $D/run-id.txt;
   gh run download <id> -n witness-<id> -D $D; gh run view <id> --log > $D/job.log`.
