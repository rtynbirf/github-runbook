# TODO · github-runbook — что осталось сделать
> Живой трекер-мемо Волны ×5 (2026-11-09). Полный реестр аккаунта: github-runbook → РЕЕСТР-НЕДОДЕЛАННОГО-2026-11-09.md · мастер-индекс: github-runbook#10.

## 1. Открытые issues (3 шт.)
- #12 — 🌊 ОТЧЁТ О ПРОДЕЛАНОМ · Волна ×4 «Законное закрытие + добивание» · 195 → 127 · 12 суббатчей → https://github.com/rtynbirf/github-runbook/issues/12
- #11 — 🌊 ОТЧЁТ О ПРОДЕЛАНОМ · Волна ×3 «Добивание» · 42 предложения · 97 файлов · 42 пломбы → https://github.com/rtynbirf/github-runbook/issues/11
- #10 — 🧾 РЕЕСТР НЕДОДЕЛАННОГО 2026-11-09 · Волна ×3 · МАСТЕР-ИНДЕКС (полный нумерованный список × 41 репо) → https://github.com/rtynbirf/github-runbook/issues/10

## 2. Честные хвосты ⬜ (нужен хозяин/секрет/внешний сервис)
- ⬜ #10 (мастер-индекс РЕЕСТРА), #11/#12 (отчёты волн ×3/×4) — судьба решается ХОЗЯИНОМ: волна ×5-E их не комментирует и файлы РЕЕСТР/ОТЧЁТ-ВОЛНА не трогает вовсе (закон append-only)

## 3. Что делать следующей волне
- ✅ ×6: срез считает 42 репо живым API (§8 РЕЕСТРА), открытых 99 (-26 к ×5)
- мемо-файлы этого репо (TODO/KNOWN_ISSUES) — только добавление; реестровые и отчётные файлы не редактируются волнами

## 4. Волна ×18 (10.11.2026) — дополнение
- ✅ ×18: рой-будильник (живой dispatch пульта из публичного флагмана) · immutable releases ×141 живым PATCH (вскрытие API) · Security Insights v2.2.0 + CUE-CI 🟢 · dependency-review · триаж #70 (tolerable_risk) · линтер имён (П-34 закрыт, rc=0 на 46) · uace-polymat LICENSE (MIT)
- ⬜ хвосты: FG перевыпуск (сегодня 19:58 UTC!) · Pro для приватных (immutable + минуты) · auto-triage rules (UI-only) · свежий разрез счётчика 81 (combain-v2 12, polymath-atlas 4, uace-polymat 4…)

## 5. Волна ×23 (18.11.2026) — FSM-кампания уведомлений
- ✅ ×23: инбокс-флуд диагностирован байтами (1039+ нитей/10ч, 84–92% ci_activity от пушей роя токеном владельца) · FSM-sweep съел инбокс идемпотентно (DELETE 204/404) · dependabot-машина обезврежена: open-pull-requests-limit:0 в uace(`372ed0e`) и index(`aa823359`), 3 PR закрыты самим dependabot · верб Н-8 ЗАКРЫТ исполнением · верб А6-4 честно ЗАМОРОЖЕН (0 байт, дедлайн 14-12 в МАСТЕР-ИНДЕКСЕ) · МАСТЕР-ИНДЕКС создан: МАСТЕР-ИНДЕКС-РЕЕСТРОВ-2026-11-18.md · постоянный FSM-автопилот: scripts/notifications_fsm.py + .github/workflows/notifications-fsm.yml (cron */30 + dispatch, леджер append-only)
- ⬜ хвосты: финальная верификация нуля после rate-limit reset · (по желанию Хозяина) веб-галочка «Only notify for failed workflow runs» — API недоступна

## 6. Волна 2026-12-30 — свежий срез флота живым API (95/95, UNKNOWN=0)
> Источник: governor-fleet-audit run `52759566079` (owner_scoped, 13:33 UTC, 1045 записей) + добивка тем же адаптером (`GitHubReadOnlyAdapter`, идентичная семантика) для 40 репо, оставшихся UNKNOWN из-за транзиентных отказов проба; неоднозначность 404-на-contents у protochelovek разрешена вторым независимым пробом (actions API: 0 воркфлоу; в `.github` только social-preview.png).

| Метрика флота | Значение |
|---|---|
| репозиториев | **95** (main=95, публичных=95, архивных=0) |
| воркфлоу всего | **1223** (среднее 12,9/репо; max 32 — polymath-os; 0 — protochelovek) |
| `pull_request_target` | **0** по всему флоту ✅ |
| ruleset-гарды (deletion + non_fast_forward) | **91/95** ✅ |
| классическая branch protection | 46/95 |
| mutable `uses:` (tag вместо SHA-40) | **184 в 82 репо** ⚠️ |
| воркфлоу без верхнего `permissions:` | **58 в 53 репо** ⚠️ |
| репозиториев БЕЗ защиты вовсе | **4** 🔴 khozyain-mirror · pid-integrity · protochelovek · witness-protocol |

Топ-5 mutable-uses: polimat-hub 9 · index 5 · rtynbirf 4 · code 4 · witness-protocol 3.

- ⬜ хвосты следующей волне: (1) защита 4 голых репо (ruleset или branch protection — решает критерий органа); (2) SHA-пиннинг 184 tag-ссылок (родственно repo-doctrine#97/#98); (3) `permissions:` в 58 воркфлоу
- ✅ выполнено этой волной: срез 95/95 без единого UNKNOWN — впервые после ×6 (тогда 42 репо); семантика ключей не менялась

### 6.1. Дополнение (2026-12-30, тот же такт): хвост-1 закрыт исполнением
- ✅ защита 4 голых репо: ruleset `polimat-guard` (deletion + non_fast_forward, `~DEFAULT_BRANCH`, active) поставлен живым POST в khozyain-mirror (`30905007`), pid-integrity (`30905008`), protochelovek (`30905011`), witness-protocol (`30905013`) — верифицировано детальным пробом; флот теперь **95/95** с гардами (было 91/95). Пуш не блокируется (гарды только против deletion/force-push).
