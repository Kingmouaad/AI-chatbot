# Backend: how it works

This file explains everything in `api/`: the FastAPI service, the database, the "AI" that answers chat messages, and how the Next.js frontend (`web/`) talks to it.

---

## 1. The short version

- The backend is a **FastAPI** app (Python 3.13) in `api/app/`.
- Data lives in **one Neon Postgres database** with the **pgvector** extension. The frontend's login system (Better Auth) uses the same database.
- The "AI" is **not an LLM**. There is no OpenAI or Claude call anywhere. It is a small NLP pipeline with four layers, tried in order:
  1. **Regex rules**: greetings, hours, menu.
  2. **Intent classifier**: TF‑IDF + Logistic Regression (scikit‑learn).
  3. **FAQ retrieval**: TF‑IDF vectors stored in pgvector, matched by cosine distance.
  4. **Prolog policy** (pytholog): rewrites a few FAQ answers depending on who is asking (student, teacher, worker, outsider).
- Each chat exchange is saved to the `chat_messages` table. Users can rate a reply 👍 or 👎.
- On Vercel, web and API share one domain. Requests to `/backend/*` go to FastAPI and everything else goes to Next.js.

```
Browser (Next.js UI)
   │  fetch POST /chat {message, role}
   ▼
FastAPI  ──►  pipeline.handle()
                 ├─ rules.match()        regex      → DB menu/hours
                 ├─ classifier.predict() sklearn    → intent + confidence
                 ├─ retrieval.search()   pgvector   → best FAQ row
                 └─ kb (Prolog)          role policy → reworded answer
              save row in chat_messages
   ◄── {reply, suggestions, intent, source, message_id}
```

---

## 2. Folder map

```
api/
├── app/
│   ├── main.py          FastAPI app, CORS, /health /menu /hours, 422 handler
│   ├── chat.py          POST /chat, PUT /chat/{id}/rating
│   ├── config.py        env vars, DB URL fix-ups, AI thresholds
│   ├── db.py            SQLAlchemy engine + session-per-request (get_db)
│   ├── models.py        4 tables (menu_items, opening_hours, faq_chunks, chat_messages)
│   ├── schemas.py       Pydantic request/response models + input validation
│   ├── queries.py       small DB helpers (menu for a day, hours)
│   └── nlp/
│       ├── pipeline.py  the brain: decides which layer answers
│       ├── rules.py     regex rules + day parsing + reply formatting
│       ├── classifier.py loads classifier.joblib, predicts intent
│       ├── retrieval.py  loads retrieval.joblib, vector search in Postgres
│       ├── kb.py         Prolog facts/rules about who pays what
│       └── artifacts/    trained models (classifier.joblib, retrieval.joblib)
├── alembic/             database migrations (one: initial_schema)
├── data/seed/           CSVs: menu, hours, FAQ, intent training examples
├── scripts/             train_classifier, train_retrieval, seed_db
└── tests/               test_validation.py (no DB), test_pipeline.py (needs DB)
```

---

## 3. Configuration (`app/config.py`)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | **Required**, with no fallback on purpose. Accepts `postgresql://` (the form the web app uses) and rewrites it to `postgresql+psycopg://` for psycopg 3, so both Vercel services can share one value. If it has `sslmode=verify-*`, the app adds certifi's CA bundle as `sslrootcert`. Vercel has no root cert file on disk, so without this every query fails. |
| `CORS_ORIGINS` | Comma-separated list of allowed browser origins. Defaults to `http://localhost:3000`. |
| `VERCEL` | Set automatically on Vercel. When present, every route is mounted under `/backend` (`API_PREFIX`). Locally, routes sit at the root. |

AI tuning constants, also in `config.py`:

| Constant | Value | Meaning |
|---|---|---|
| `CLASSIFIER_CONFIDENCE_THRESHOLD` | `0.3` | If the classifier's top probability is below this, the message counts as `out_of_scope`. The value was picked from cross-validated confidence and sits near the 10th percentile of correct predictions. |
| `RETRIEVAL_DISTANCE_THRESHOLD` | `0.6` | An FAQ only matches if its cosine distance is ≤ 0.6. |
| `EMBEDDING_DIM` | `61` | Size of the TF‑IDF vocabulary fit on `faq_seed.csv`. It **must** match the `vector(61)` column. If you change the FAQ CSV, retrain, update this number, and write a migration. |

---

## 4. Database (`app/models.py`)

| Table | Columns | Notes |
|---|---|---|
| `menu_items` | name, description, price, category (breakfast/lunch/dinner/snack), dietary_tags (text[]), day_of_week | A weekly menu that repeats: 0 = Monday … 6 = Sunday. |
| `opening_hours` | day_of_week (unique), open_time, close_time, note | One row per weekday. |
| `faq_chunks` | question, answer, category, **embedding vector(61)** | The FAQ knowledge base. `embedding` is the TF‑IDF vector of the *question*. |
| `chat_messages` | user_message, detected_intent, source, bot_response, matched_faq_id, classifier_confidence, retrieval_distance, rating, created_at | A log of every exchange. It is meant to become real training data later. |

The schema is created by Alembic (`alembic/versions/fcede20de96c_initial_schema.py`), which also runs `CREATE EXTENSION IF NOT EXISTS vector`.

Sessions: `db.get_db()` opens one SQLAlchemy session per request and closes it afterwards. FastAPI injects it with `Depends(get_db)`.

Better Auth (frontend) creates its own tables (`user`, `session`, `account`, …) in the same database through `web/scripts/migrate-auth.mjs`. The API never reads those tables.

---

## 5. HTTP API

All paths below are relative. Locally the base is `http://localhost:8000`. On Vercel it is `https://<domain>/backend`.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"status":"ok"}` |
| GET | `/menu` | `?day_of_week=0..6` (optional, defaults to today) | list of menu items |
| GET | `/hours` | none | opening hours for all 7 days |
| POST | `/chat` | `{"message": str ≤1000, "role": "student"\|"teacher"\|"worker"\|"outsider"}` (role defaults to `outsider`) | `{reply, suggestions[], intent, source, message_id}` |
| PUT | `/chat/{message_id}/rating` | `{"rating": 1 \| -1 \| null}` | `204`, or `404` if the id is unknown |
| GET | `/docs` | none | Swagger UI (`/backend/docs` on Vercel) |

The frontend only calls `/chat` and `/chat/{id}/rating`. `/menu` and `/hours` exist for direct use and testing.

### Input validation (`schemas.py`, `main.py`)
Bad input should get a clean `422`, never a `500`:
- `message` is capped at 1000 characters, the same size as the DB column.
- `message` may not contain a NUL byte, because Postgres text can't store one.
- `rating` must be a real integer `1` or `-1`, or `null`. `true` and `1.0` are rejected.
- `message_id` must be between 1 and 2³¹−1, so an oversized id gets a 404 instead of a DB overflow.
- The custom 422 handler **never echoes the input back**. FastAPI's default handler does, and that breaks on lone surrogates and makes huge responses.

---

## 6. The AI: how a chat message is answered

Everything goes through `pipeline.handle(db, text, role)` in `app/nlp/pipeline.py`. The first layer that produces an answer wins.

### Step 1: Rules (`rules.py`), with `source = "rule"`
Fast, predictable regex matching:
1. **Ramadan + hours**: if the message mentions Ramadan and hours, the rules deliberately step aside. That question is answered by the FAQ, through step 3.
2. **Greeting**: matches only when the whole message is a greeting ("hi", "hello there"). A message like "hi, when do you close?" is not treated as a greeting.
3. **Hours** (`hours|open|close|closing|opening`): reads the opening hours from the DB for the requested day.
4. **Menu** (`menu|lunch|breakfast|dinner|serving|served`): reads the menu items from the DB for the requested day. "food" and "eat" are left out because they also show up in FAQ questions like "is the food halal".

Day resolution (`resolve_day`) understands `tomorrow`, `today` and the English weekday names. If none of these appear, it uses today.

Example reply: `On Monday: Omelette & Bread (breakfast, 150 DA); Chicken Couscous (lunch, 350 DA); …`

### Step 2: Intent classifier (`classifier.py`), with `source = "classifier"`
If no rule matched, the message goes to a scikit‑learn pipeline: `TfidfVectorizer → LogisticRegression`, loaded from `artifacts/classifier.joblib`.
- It was trained on `data/seed/intents_train.csv`: 126 examples across 5 intents (`menu_query`, `hours_query`, `faq`, `feedback`, `out_of_scope`, about 25 each).
- It returns `(intent, confidence)`. If confidence is below 0.3, the intent becomes `out_of_scope`.
- What happens for each intent:
  - `menu_query` / `hours_query`: the same DB lookup and formatting as the rules. This catches phrasings the regex misses, like "what's cooking today".
  - `feedback`: a fixed thank-you reply.
  - `faq`: go to step 3.
  - `out_of_scope`: fallback reply (`source = "fallback"`).

### Step 3: FAQ retrieval (`retrieval.py`), with `source = "retrieval"`
For the `faq` intent:
1. The message is turned into a 61-dimension TF‑IDF vector with `artifacts/retrieval.joblib`. That vectorizer was fit on the FAQ questions.
2. Postgres and pgvector find the closest stored question: `ORDER BY embedding <=> query LIMIT 1`, using cosine distance.
3. If the distance is ≤ 0.6, the stored answer is used. Otherwise the user gets the fallback reply.
4. Edge case: a message that shares no word with the FAQ vocabulary becomes a zero vector, and its cosine distance is `NaN`. The code checks `not distance <= threshold` so that `NaN` is rejected instead of slipping through as a match.

There is no vector index. With 16 FAQ rows, a full scan is instant.

### Step 4: Role-aware answers (`kb.py` + `pipeline.role_answer`)
Some FAQ answers depend on who is asking. The policy is written as **Prolog** facts and rules, using pytholog:

```prolog
staff(teacher).  staff(worker).  visitor(outsider).
pays(student, discounted).
pays(R, staff_price) :- staff(R).
pays(R, full_price)  :- visitor(R).
cash_only(R) :- visitor(R).
```

`role_answer()` asks Prolog and rewords two FAQs:
- *"Is there a student discount?"*: students keep the stored answer. Teachers and workers are told they pay the staff price. Outsiders are told they pay the full price.
- *"How can I pay at the cafeteria?"*: outsiders are told the visitor answer (cash only, and the meal card is only for students and staff).

Every other FAQ answer is returned unchanged. Before the role is placed into a Prolog query, `kb._query` checks that it is a plain lowercase ASCII word, which prevents Prolog injection.

### Step 5: Logging (`chat.py`)
`POST /chat` saves one row in `chat_messages`. The row holds the message, the reply, which layer answered (`source`), the intent, the confidence, the retrieval distance and the matched FAQ id. The response includes `message_id`, which the frontend uses for ratings. `suggestions` is always the same three follow-up prompts.

### Summary of `source` values
| source | Meaning |
|---|---|
| `rule` | A regex rule answered (greeting, hours, menu). |
| `classifier` | The ML classifier picked menu, hours or feedback. |
| `retrieval` | An FAQ answer was found by vector search, possibly reworded by Prolog. |
| `fallback` | Nothing was confident enough: "Sorry, I didn't quite get that…" |

---

## 7. Training and seeding (offline)

The models are trained offline, and the API only loads the results. Run these from `api/` (on Windows, use `.venv/Scripts/python.exe`):

```bash
python -m alembic upgrade head          # create tables + vector extension
python -m scripts.train_retrieval       # fit TF-IDF on FAQ questions -> retrieval.joblib, prints EMBEDDING_DIM
python -m scripts.train_classifier      # 5-fold CV report + confusion matrix, then fit on all data -> classifier.joblib
python -m scripts.seed_db               # wipe & reload menu, hours, FAQ (embeds FAQ questions with retrieval.joblib)
python -m uvicorn app.main:app --reload # serve on :8000
python -m pytest tests                  # test_validation needs no DB; test_pipeline needs a seeded DB
```

Order matters: `seed_db` needs `retrieval.joblib` to exist first.

`scikit-learn==1.9.1` and `pytholog==2.4.1` are pinned. The `.joblib` files are pickles and must be loaded by the same sklearn version that wrote them. Both `.joblib` files are committed, because Vercel can't train them at deploy time.

If you change `faq_seed.csv`, do all of these: retrain retrieval, update `EMBEDDING_DIM`, add an Alembic migration for the new vector size, then re-seed.

---

## 8. How the frontend talks to the backend

### Two different "backends"
The frontend talks to **two** server-side pieces:

| Piece | Lives in | Used for |
|---|---|---|
| **FastAPI** (`api/`) | Python | Chat answers and ratings |
| **Better Auth** (`web/app/api/auth/[...all]/route.ts`) | Next.js route handler | Sign-up and sign-in (email/password, optional Google), sessions, the user's `role` field |

They don't call each other. They share only the Postgres database, and each uses its own tables.

### The chat call, step by step
1. **Login**: `AuthGate.tsx` asks Better Auth for the session (`authClient.useSession()`). With no user, it redirects to `/auth`. `proxy.ts` also redirects early when there is no session cookie.
2. **Role**: `ChatView.tsx` reads `session.user.role`. Users choose their role at sign-up or later on the Profile page. If it is missing, it is `"outsider"`.
3. **Send**: `send()` calls `sendChat(message, role)` from `web/lib/api.ts`:
   ```ts
   fetch(`${API_URL}/chat`, { method: "POST", body: JSON.stringify({ message, role }) })
   ```
   This runs **in the browser**, directly against FastAPI. No Next.js server code sits in between.
4. **Thinking delay**: the UI waits for whichever takes longer, the API reply or 3 seconds (`THINK_MS`), so the answer feels generated. Then `BotMessage.tsx` types the reply out character by character with GSAP.
5. **Rating**: 👍 or 👎 calls `sendRating(message_id, 1 | -1 | null)`, which sends `PUT /chat/{id}/rating`. The UI updates right away and rolls back if the request fails.
6. **History**: the backend has no idea what a conversation is. Every message is independent. The chat sidebar is stored in the browser's **localStorage**, one key per account (`cafeteriaai.chats.<userId>`), in `web/lib/chats.ts`.

### Where `API_URL` points
| Environment | `NEXT_PUBLIC_API_URL` | Result |
|---|---|---|
| `next dev` | not set, so `http://localhost:8000` | Cross-origin, so FastAPI's `CORS_ORIGINS` must include `http://localhost:3000`. |
| Vercel build (`web/.env.production`) | `/backend` | Same origin. `vercel.json` sends `/backend/*` to the FastAPI service, and FastAPI mounts its routes under `/backend` because `VERCEL` is set. No CORS needed. |

`vercel.json`:
```json
"rewrites": [
  { "source": "/backend/(.*)", "destination": { "service": "api" } },
  { "source": "/(.*)",         "destination": { "service": "web" } }
]
```

---

## 9. Limitations and things to know

- **The API has no authentication.** `/chat` and `/rating` are public. Anyone can call them, and anyone can send any `role`, so the role-based wording is a convenience, not a security control. If role or rating ever needs to be trusted, the API must check the Better Auth session (for example, by reading the session table with the cookie token).
- **Anyone can rate any message.** Rating ids are sequential and the endpoint doesn't check who owns the message.
- **English only.** The regex rules, TF‑IDF vocabularies and weekday names are all English.
- **Small data.** 126 training examples and 16 FAQs. The classifier's confidence ranges overlap a lot, so expect some misrouting. `chat_messages` plus ratings is the intended path to a bigger, real dataset.
- **Placeholder content.** The menu, prices (DA), hours, FAQs and the Prolog policy are seed data, not real cafeteria policy.
- **Fixed suggestions.** The same three follow-up prompts are returned every time.
- **"Today" uses the server's clock.** `date.today()` runs on the server. On Vercel that is UTC, which can differ from local time around midnight.
