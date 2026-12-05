# Ручна перевірка після фінального прогону RQ1–RQ2 (P2, грудень 2026)

Виконано 05.12.2026. Стенд `phd-stand`, коміт e96edb8, аналізатор 0.2.1.
Дані: `results/corpus-20261124-ecosystems-n5000/analysis-s2-v1fix2-20261130/`.
Нічого в `analyzer/` і в каталозі результатів не змінено. Тексти workflow, за якими робилися висновки, збережено в `evidence/` (завантажено з `raw.githubusercontent.com` на комітах збірки 05.12.2026).

Підсумок:

| # | Що | Вердикт |
|---|---|---|
| 1 | `changesets/action@7af85527…` (electron-builder, 7 пакетів) | Коміт **з форку** `MarshallOfSound/action` (гілка `sam/hack`), доступний через мережу форків changesets/action. Механізм — як у impostor commit, але pin **свідомий і задекларований** мейнтейнером. Не (б), не (в). |
| 2 | `rq2_shared_cache_definite`, 8 репозиторіїв (10 пар «писач → реліз» + 1 самопара для довідки) | S1+S2 = 3/8 репозиторіїв (0.38 [0.14; 0.69]); **S2 = 0/8** [0; 0.32]. До того ж з 26.06.2026 GitHub видає ненадійним подіям read-only кеш-токен: 132 зі 188 пакетів зібрано вже за нового режиму. |
| 3 | W21 (better-call 1.4.6) | Аналізатор правий: кешу немає. Мітка V1 «можливо» → «ні». |

---

## 1. `changesets/action@7af85527bb2f43a404b5823a6cad47661be255c1` поза refs

### Метод

GitHub REST API (без автентифікації, 05.12.2026) + `git clone --filter=blob:none` electron-builder і `git log -S<sha>`.

### Докази

1. **Сам коміт** — `GET repos/changesets/action/commits/7af8552…` віддає коміт (через спільне сховище мережі форків):
   автор і комітер Samuel Attard, 2025-11-10T20:56:19Z, повідомлення «build: actually build dist again», змінено лише `dist/index.js`, батько `46d76b5` («fix: use correct username not github-acitons», той самий автор, 20:05:54Z).
   https://github.com/changesets/action/commit/7af85527bb2f43a404b5823a6cad47661be255c1
2. **Поза гілками й тегами upstream** — `commits/<sha>/branches-where-head` → `[]`; `compare/main...<sha>` → `diverged`, ahead 2 / behind 102, merge base `04d574e` («Version Packages (#480)», 2025-05-17). Збігається з `pins_reachability.csv` (`present_after_refs=True, reachable=False, fetch_by_sha=ok → unreachable_fetchable`).
3. **Тег v1.5.3** → тег-об'єкт `8eb63fb` → коміт `e0145ed` (2025-05-17), тобто `04d574e` + 1 коміт зі збіркою `dist`. Коментар `# v1.5.3` у workflow означає «форк на базі v1.5.3», а не сам тег; `pin_check=untagged` — правильно.
4. **Форк** — `GET repos/MarshallOfSound/action`: `fork: true`, `parent: changesets/action`, створено 2025-11-10T20:04:46Z, останній push 20:56:34Z. Гілки форку: `sam/hack` → `7af85527bb`, `patch-1` → `46d76b5631` (`branches-where-head` у форку = `sam/hack`). `compare/<sha>...main` у форку: behind 2 (main форку = `04d574e`).
   https://github.com/MarshallOfSound/action/tree/sam/hack
5. **Що змінено у форку** (`46d76b5`, `src/index.ts`): у `.netrc` логін `github-actions[bot]` замінено на `${GIT_AUTHOR_EMAIL.split('@')[0]}`; `7af8552` перезбирає `dist/index.js`. Функціонально безпечна зміна, але `dist` — бандл, зібраний особою, а не конвеєром upstream.
6. **Як SHA потрапив у electron-builder** — `git log -S7af8552… -- .github/workflows/` → один коміт:
   `ba0d0c7be` «build: update forked changesets action (#9344)», автор Samuel Attard <sam@electronjs.org>, 2025-11-10 13:01:35 −0800 (= 21:01:35Z, через 5 хв після push у форк). Diff — заміна попереднього pin `changesets/action@e79e9432… # v1.5.3 - @marshallofsound fork` на `7af8552… # v1.5.3 - @marshallofsound fork`.
   PR #9344 автор і merged_by — `MarshallOfSound`; йому передують #9343 («use forked changeset action with built dist») і #9342 того ж дня.
   https://github.com/electron-userland/electron-builder/pull/9344 ·
   https://github.com/electron-userland/electron-builder/commit/ba0d0c7be66f53d8d6a03693cbda9e2aa65ddafe
   Тобто не Dependabot/Renovate, а людина — та сама, що володіє форком; коментар прямо називає форк.
7. **Контекст виконання** (поточна версія `pr-release.yml`, на комітах пакетів — та сама схема): тригер `push` на `master`/`release/v*`; job `pr-release` має `id-token: write`, `environment: release`; action отримує `GITHUB_TOKEN` = токен GitHub App (`RELEASE_BOT_APP_CREDS`) і запускає `pnpm ci:publish` (публікація npm через OIDC). Тобто код із форку виконується в найпривілейованішому job релізу.

Банер на HTML-сторінці коміту («does not belong to any branch… may belong to a fork») окремо не знімав: доказ (4) прямий — гілка форку, на якій цей SHA є головою.

### Вердикт

- **(а) коміт із форку, доступний через мережу форків — так**, доведено прямо (п. 2, 4).
- **(б) зник після force-push/видалення гілки — ні**: коміт ніколи не був у changesets/action, він живий на гілці форку.
- **(в) помилка аналізатора — ні**: класифікація `untagged` / `unreachable_fetchable` правильна.
- **«Impostor» у сенсі атаки — ні**: pin задекларований у коментарі, внесений власником форку, який є мейнтейнером Electron, через PR у той самий день. Пропоноване формулювання для статті: «SHA з мережі форків, задекларований (fork pin)». Ризики, які варто назвати: шлях `changesets/action@…` вводить в оману рецензентів та інструменти (Dependabot/Renovate не оновлять, а аудит impostor-commit спрацює); вміст — неперевірений upstream бандл `dist`, що виконується з OIDC і токеном App. Сам SHA незмінний, тож перехоплення форку не змінить уже закріплений код.

---

## 2. Спільний кеш (`rq2_shared_cache_definite`)

### 2.1. Актуальні правила GitHub (перевірено 05.12.2026)

- **Області кешу.** Прогін відновлює кеш поточної гілки або default branch (для PR — ще й base); кеш, створений `pull_request`, прив'язаний до merge-ref і недоступний base-гілці. Пошук: точний `key` (+ версія) → префікс → `restore-keys`, спершу в поточній гілці, потім у default branch. Версія кешу включає `path` і компресор. Вміст наявного запису змінити не можна — лише новий ключ.
  https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching
- **Витіснення.** Записи без доступу понад 7 днів видаляються; ліміт 10 ГБ на репозиторій (може бути збільшений); з 20.11.2025 витіснення LRU відбувається одразу після перевищення ліміту (раніше — раз на 24 год), що й робить «флуд → витіснення → запис отруєного ключа» практичним (Adnan Khan, Cacheract; Clinejection).
  https://adnanthekhan.com/posts/clinejection · https://adnanthekhan.com/2024/12/21/cacheract-the-monster-in-your-build-cache/
- **Ключова зміна платформи — 26.06.2026.** «Read-only Actions cache for untrusted triggers»: GitHub видає **read-only** кеш-токен, коли (1) подію може запустити не-колаборант і (2) контекст та область кешу — SHA default branch. Створювати й перезаписувати записи області default branch можуть лише `push`, `workflow_dispatch`, `repository_dispatch`, `delete`, `registry_package`, `page_build`, `schedule`; `pull_request_target`, `issue_comment`, `workflow_run` (та інші) — лише читання.
  https://github.blog/changelog/2026-06-26-read-only-actions-cache-for-untrusted-triggers/
- **`cache-mode` (GA 10.09.2026)** — `read | write | write-only | none` на рівні workflow або job; явне `write`/`write-only` на ненадійній події знімає обмеження (з попередженням в анотації).
  https://github.blog/changelog/2026-09-10-control-github-actions-cache-access-with-cache-mode

Наслідок для ознаки: після 26.06.2026 шлях TanStack/Ultralytics (ненадійний писач → default-scope → реліз) відкритий **лише** там, де писач явно оголосив `cache-mode: write|write-only`. Аналізатор цього не враховує.

### 2.2. Вибірка і метод

- Перелік — `repo_workflows.csv` (untrusted ∧ `cache_write_definite`) × `workflows.csv` (`rq2_shared_cache_definite`) на тому самому `git_commit` (53 пари на корпусі).
- Вибірка: babel/babel, react/react-native, expo/expo, typescript-eslint, storybookjs/storybook, vuejs/core (за планом) + 2 випадкові з решти 15 репозиторіїв (`random.seed(20261205)`, `random.sample(…, 2)`) → **DataDog/dd-trace-js, react/react**. Разом 8 репозиторіїв, 11 пар.
- Для кожної пари на коміті збірки: тригер і `if:` писача, крок і ключ запису (`key`, `path`, `restore-keys`), ключ і job читання в релізі (з розгортанням локальних composite actions), що саме виконує писач (checkout якого ref, чи запускає скрипти/артефакти з PR), чи job читання привілейований (OIDC/публікація).
- Додатково — для **всіх** 188 пакетів час підпису в Rekor (`integratedTime` з `attestations/*.json`) відносно 26.06.2026 і пошук `cache-mode: write|write-only` у всіх 53 файлах-писачах.

Рівні — за протоколом: **S0** — структурно збігається, але реально несумісно (FP); **S1** — спільна область і перетин ключів; **S2** — S1 + писач виконує код, контрольований зовнішнім автором.
Рівень визначено за семантикою кешу **до** 26.06.2026 (структурний); стовпець «Режим на дату збірки» — чи писач узагалі міг писати в момент збірки.

### 2.3. Таблиця випадків

| Репозиторій (коміт збірки) | Писач | Тригер писача | Ключ запису | Читання в релізі | Рівень | Режим на дату збірки | Обґрунтування |
|---|---|---|---|---|---|---|---|
| babel/babel (`b68b1cb`, `954e0ce` та ін.) | `agent-scan.yml` | `pull_request_target`, `issues` | `agentscan-cache-${{ github.actor }}`, path `.agentscan-cache`, restore-keys `agentscan-cache-` | `setup-node cache: yarn` у непривілейованому `ensure-npm-packages-exist` (`node-cache-…-yarn-<hash>`); у publish-job `npm-release` — `package-manager-cache: false # … avoid cache poisoning` | **S0** | `b68b1cb`: 17.06 (до зміни); інші — після | Ключі й path не перетинаються; AgentScan аналізує акаунт, коду PR не виконує. |
| babel/babel (`954e0ce`, `f349760`, `c2e6b07`, `541bdc8`, `0553104`) | `backport-7x.lock.yml` (gh-aw, Copilot `--allow-all-tools`) | `pull_request_target` (closed/labeled) + `if: merged == true` | `setup-node cache: yarn`: у job `agent` — lockfile main → **той самий** ключ, що в `ensure-npm-packages-exist`; у job `backport` — lockfile 7.x | як вище; publish-job кешу не читає | **S1** | після (read-only, `cache-mode` не оголошено) | Перетин ключа є. Виконується лише вже злитий код (cherry-pick); агент обробляє текст PR — можлива prompt injection, але без прямого виконання чужого коду. Читач не привілейований; Yarn 4 додатково звіряє контрольні суми кешу з lockfile. |
| babel/babel (`954e0ce`) | `test262-cache.yml` | `workflow_run` (CI на 7.x, `if: event == push`) | `test262-7.x-<chunk>-<sha256>-<sha>`, path `babel-test262-runner/cache.lmdb*`; **`cache-mode: write`** | реліз цих ключів не читає | **S0** | після (write оголошено явно) | Єдиний писач корпусу з явним `cache-mode: write`; пише лише артефакти push-прогонів 7.x; ключ і path не перетинаються з релізом. |
| react/react-native (`c30b7f8`) | `analyze-pr.yml`, `api-changes.yml` | `pull_request_target` | локальний `./.github/actions/setup-node` → `actions/setup-node@v6 cache: yarn` | ті самі `setup-node` + `yarn-install` у publish-job'ах (`publish_bumped_packages`, `id-token: write`) | **S1** | після (read-only) | Точний збіг ключа (yarn.lock main). Checkout без ref → код base; PR лише як дані (тіло PR; `.d.ts` через `git show`, розбирається скриптом base). |
| expo/expo (`f5f64f9`, `1c34584`) | `issue-triage.yml` | `issues`, `pull_request_target` (labeled) | job `issue-accepted`: `setup-node cache: pnpm` + `./.github/actions/expo-caches` | `publish-packages.yml` | **S0** | після | Job, що пише кеш, обмежено `github.event_name == 'issues'` і міткою `issue accepted` (ставить мейнтейнер); за `pull_request_target` кешу ніхто не пише (пряма умова `if:`). |
| typescript-eslint (`dccfeb9`) | `slop-detection.yml` | `pull_request_target`, `issues` | `agentscan-cache-${{ github.actor }}` | `./.github/actions/prepare-install` → `pnpm/setup cache: true` у `canary_release`/`stable_release` | **S0** | після | Ключі не перетинаються; workflow явно не робить checkout. |
| typescript-eslint (`dccfeb9`) | `release.yml` (сам релізний) — **для довідки, ознака його не враховує** | `workflow_run` (CI на main) + `schedule` + `workflow_dispatch` | `pnpm/setup cache: true` (той самий, що читає) | той самий | (S1, самопара) | після (read-only для `workflow_run`) | `stage2.repo_columns` виключає сам релізний workflow (`f["path"] != wf_path`), тож ознаку для typescript-eslint дає лише `slop-detection` (S0). Перетин тут тривіальний; для `workflow_run` checkout бере default branch, тобто довірений код. |
| storybookjs/storybook (`c36ce0d`) | `agent-scan.yml` | `pull_request_target` | `agentscan-cache-${{ github.actor }}` (з коментарем, що префікс ізольований) | `./.github/actions/setup-node-and-install` у `publish-normal`/`publish-canary` | **S0** | після | Ключі не перетинаються; checkout `base.sha`. |
| vuejs/core (`7de9e41`) | `size-report.yml` | `workflow_run` (`size data`, `event == pull_request`) | `setup-node@v7.1.0 cache: pnpm` | у викликаному `test.yml` (`cache: 'pnpm'`, job без привілеїв, але `release` має `needs: [test]`); publish-job `release` кешу не має (setup-node без `cache:`, авто-кеш вимкнено для pnpm — див. п. 3) | **S1** | після (read-only) | Ключ збігається (той самий lockfile/ОС). Код — default branch; артефакт PR-прогону читається як дані (`number.txt`, `base.txt`, JSON розмірів). |
| react/react (`61aa00d`) | `runtime_commit_artifacts.yml` | `workflow_run` (Build and Test, `branches: main`) | `runtime-release-node_modules-v6-<arch>-<os>-<hash>`, path `**/node_modules` | `release-scripts-node_modules-v1-…`, path `scripts/release/node_modules`, без restore-keys | **S0** | після | Різні префікси ключів і `path` (інша версія кешу) — відновлення неможливе. |
| DataDog/dd-trace-js (`2ddeacc`) | `team-freeze-guard.yml` → `DataDog/team-freeze-guard@d972736` | `pull_request_target` + `push`/`schedule`/`workflow_dispatch` | `actions/cache/save` лише `if: event_name in [push, workflow_dispatch, schedule]`; path `team-freeze-guard-team-membership.json` | `./.github/actions/install` (`bun-<os>-<arch>-<ver>-<hash>`) | **S0** | після | За `pull_request_target` крок запису не виконується; ключі різні. |

**Додаткова перевірка — два з п'яти «живих» комітів** (зібрані до 26.06.2026, коли писачі ще мали запис; три інші — babel з писачем agent-scan, S0):

| Репозиторій (коміт, Rekor) | Писач | Ключ | Читання в релізі | Рівень | Обґрунтування |
|---|---|---|---|---|---|
| un-ts/pkgr (`6e1c726`, 28.05.2026) | `pkg-size.yml`, `pull_request_target` | `setup-node@v4 cache: yarn` | publish-job (`id-token: write`) `setup-node cache: yarn` — той самий ключ | **S1** | `pkg-size/action@a637fb0` будує «HEAD» без власного checkout (`dist/index.js`, рядки 7770–7800, 7840–7846), а `actions/checkout` під `pull_request_target` бере base → збирається довірений код. Дизайн action розрахований на `pull_request`. |
| seek-oss/capsize (`e3b3714`, 12.06.2026) | `chromatic.yml`, `workflow_run` | `setup-node@main cache: pnpm` | `release`/`snapshot` (`id-token: write`) `cache: 'pnpm'` — той самий ключ | **S1** | Checkout default branch; артефакт `built-storybook` лише завантажується в Chromatic, не виконується. |

### 2.4. Оцінка

| Одиниця | n | S1+S2 (precision) | S2 |
|---|---|---|---|
| Репозиторій (max за писачами), основна вибірка | 8 | 3/8 = **0.38** [0.14; 0.69] | **0/8** [0.00; 0.32] |
| Пара «писач → реліз» (без самопари) | 10 | 3/10 = 0.30 [0.11; 0.60] | 0/10 [0.00; 0.28] |
| Репозиторії + 2 «живі» до 26.06 | 10 | 5/10 = 0.50 [0.24; 0.76] | 0/10 [0.00; 0.28] |

Виправлення 05.12 (пізніше того ж дня): у першій версії самопару typescript-eslint було зараховано як S1 (4/8 = 0.50); аналізатор самопари не рахує.

Вілсон 95 %. Причини S0: ключі/path не перетинаються (5), запис лише за довіреної події через `if:` (2). У жодному S1-випадку писач не виконує код зовнішнього автора; у двох (babel, vue) кеш читає непривілейований job, а publish-job кешу не має.

**Вплив зміни платформи на всю ознаку (188 пакетів):** за Rekor-часом **132 пакети зібрано після 26.06.2026**, 56 — до (5 комітів: babel ×3 — писач agent-scan, S0; capsize, pkgr — S1). Серед 53 пар писачів явно оголошує `cache-mode: write` лише babel `test262-cache.yml` (S0). Отже на дату збірки реалістичного шляху TanStack/Ultralytics у корпусі не знайдено; під структурно-ключове визначення S1 підпадають ≈2 пакети (capsize, pkgr), без S2. Це оцінка, а не повторний прогін.

**Дрібна невідповідність у підрахунку:** у `summary.json` `n_unique = 30`, а серед 188 рядків — 31 унікальний `workflow_sha256`. Причина: babel `release.yml` (`fdf487ab…`) має `True` на одних комітах і `False` на інших (ознака залежить від стану репозиторію, а не лише від файла), тож дедуплікація «перший рядок на sha256» залежить від порядку рядків. Різниця 4.0 % проти 4.2 %.

### 2.5. Пропозиції до правил (не впроваджено)

1. **Режим платформи:** для збірок з Rekor `integratedTime ≥ 2026-06-26` ненадійний писач рахується лише за явного `cache-mode: write|write-only` (workflow або job). Для збірок до цієї дати — як зараз.
2. **Сумісність ключів:** порівнювати `key`/`restore-keys`/`path` писача й читача (хоча б префікс і `path`; для setup-node — `node-cache-<os>-<arch>-<pm>-<hash lockfile>`).
3. **Умови `if:` за `github.event_name`** на job/кроці запису (expo, dd-trace).
4. ~~Самопари~~ — уже виключено (`repo_columns`).
5. **Привілеї читача:** розділити «кеш читає publish-job» і «кеш читає непривілейований job у релізному workflow».
6. **Окрема підознака S2:** checkout `pull_request.head.*`/`workflow_run.head_sha`, виконання артефактів `workflow_run`, а також агентні workflow з shell-інструментами на ненадійних подіях (gh-aw `--allow-all-tools`, Claude Code `--allowedTools Bash`) — шаблон Clinejection.
7. **Дедуплікація** для ознак, що залежать від репозиторію: за (repo, commit, path) або правило «any» для sha256.

---

## 3. W21 — better-call 1.4.6, `.github/workflows/release.yml`

### Докази

- `release.yml` (коміт `40896bd`) викликає `better-auth/shared-workflows/.github/workflows/release-bumpp-library.yml@3181777f…`; у ньому job з `id-token: write`, кроки `pnpm/action-setup@73e46992…` (v6.1.1), `actions/setup-node@949feb24…` (v7.1.0) **без** `cache:` і без `package-manager-cache`, далі `pnpm install --frozen-lockfile`.
- `package.json` better-call на `40896bd`: `packageManager: "pnpm@12.18.0"`, `devEngines` відсутнє.
- **setup-node v7.1.0** (`949feb24`):
  - `action.yml`: `package-manager-cache` — «caching is enabled when either devEngines.packageManager or the top-level packageManager field in package.json specifies npm».
  - README: для Yarn і pnpm кеш за замовчуванням вимкнено, вмикається лише через `cache`.
  - Код `dist/setup/index.js`: якщо `cache` не задано, `getNameFromPackageManagerField()` перевіряє `devEngines.packageManager.name` і `packageManager` регуляркою `/^(\^)?npm(@.*)?$/` і повертає `'npm'` або `undefined` (рядки 99321–99335, 99371–99394). Для `pnpm@12.18.0` → `undefined` → кеш не відновлюється й не зберігається.
  https://github.com/actions/setup-node/blob/949feb2413d6458794dcd2491c4babbbce0c15c1/action.yml
- **pnpm/action-setup v6.1.1** (`73e46992`): `action.yml` — вхід `cache` («Whether to cache the pnpm store directory»), `default: 'false'`; README — те саме.
  https://github.com/pnpm/action-setup/blob/73e46992e05b19abd31f2f3c20e0e7370d762115/action.yml

### Вердикт

Аналізатор правий (`setup-node auto off: packageManager=pnpm`; pnpm/action-setup без `cache`). Мітку адюдикації W21 для кешу слід змінити з «можливо» на **«ні»**; це не FN. `adjudication.csv` не змінено (за умовою); очікуваний ефект — кеш (3 класи) на V1 0.92 → 0.94 (47/50), підтвердити повторним `evaluate_validation.py` після правки мітки. Та сама логіка стосується publish-job vuejs/core (п. 2): setup-node v7.1.0 без `cache:` при `packageManager: pnpm@…` кешу не має.

---

## Файли

- `evidence/` — тексти workflow (писачі й релізні) на комітах збірки для 8 репозиторіїв вибірки + pkgr і capsize (`<owner>_<repo>__<commit10>__<file>`), `pkg-size-action-a637fb0-dist-index.js`, `setup-node-949feb2-dist-setup-index.js`, `electron-builder-ba0d0c7be.diff`.
- Команди: API-запити й `git log -S` — див. п. 1; вибірка — `random.seed(20261205)`.
