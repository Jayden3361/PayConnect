# PayConnect Stage 0 · 첫 결제부터 환불까지

£12.50 결제 한 건을 만들고, 결제가 실패했을 때와 환불됐을 때 DB에 어떤 차이가 남는지 확인해 보자. 결제사는 성공이나 거절을 돌려주는 `MockProvider`다. 카드나 API 키는 필요 없다.

## 1. Mac에서 실행하기

압축을 풀거나 저장소를 받은 뒤 `pyproject.toml`이 있는 폴더에서 터미널을 연다. Python **3.11 이상**이 필요하다.

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
```

Python 버전이 낮다면 Homebrew에서 `brew install python@3.12`를 실행하고, 위의 가상환경 생성 줄을 `python3.12 -m venv .venv`로 바꾼다.

**바로 데모를 보고 싶으면** 아래 한 줄로 시작한다. 파이썬에 들어 있는 SQLite를 사용하고, 결제 내역은 현재 폴더의 `payconnect-demo.sqlite3`에 남는다.

```bash
DATABASE_URL=sqlite:///./payconnect-demo.sqlite3 python -m uvicorn backend.main:app
```

서버를 켠 채 [Swagger UI](http://127.0.0.1:8000/docs)를 연다. 각 항목에서 **Try it out → Execute**를 누른다. 먼저 `GET /health`가 `{"status":"ok"}`를 돌려주는지 본다.

## 2. Swagger에서 £12.50 따라가기

1. **생성** · `POST /payments`의 요청 본문을 아래처럼 바꾼다. `201`과 `"status":"succeeded"`가 나오면 `id`를 복사한다. GBP의 `currency_exponent`는 2이므로 숫자 1250은 £12.50이다.

   ```json
   {"amount_minor": 1250, "currency": "GBP", "mock_outcome": "succeeded"}
   ```

2. **조회** · `GET /payments/{payment_id}`에 복사한 ID를 넣는다. `events`와 `ledger_entries`의 내용이 어떻게 다른지 본다. `GET /payments/{payment_id}/status`에도 같은 ID를 넣어 응답을 비교한다.
3. **환불** · `POST /payments/{payment_id}/refund`에 같은 ID를 넣는다. 요청 본문은 없다. 첫 실행은 `200`, 두 번째 실행은 `409 Conflict`다. 다시 상세 조회해서 환불 항목이 정확히 한 번 추가됐는지 본다.
4. **거절** · 생성 요청에서 `mock_outcome`만 `"failed"`로 바꿔 새 결제를 만든다. 새 ID로 상세 조회와 환불을 시도한다. 생성 응답은 `201`이다. API가 거절 결과까지 결제 기록으로 저장했기 때문이다. 이 ID로는 환불이 `409`다.

| 상세 조회 시점 | `status` | `events`에 남는 기록 | `ledger_entries`에 남는 금액 |
| --- | --- | --- | --- |
| 성공 직후 | succeeded | payment_created, payment_succeeded | capture +1250 |
| 전액 환불 후 | refunded | 위 두 기록 뒤에 payment_refunded | capture +1250, refund −1250 |
| 새 결제 거절 후 | failed | payment_created, payment_failed | 빈 배열 |

실패의 이유를 찾을 때는 사건 기록부터 읽는다. 실제로 얼마가 반영됐는지 확인할 때는 장부를 본다. 환불된 결제에서 원래의 `capture`도 여전히 조회되는지 확인해 보자.

## 3. PostgreSQL에서 실제 행 확인하기

Homebrew로 로컬 PostgreSQL을 쓰는 경우다. 설치와 DB 생성은 처음 한 번만 한다. DB가 이미 있다면 해당 `createdb` 줄은 건너뛴다.

```bash
brew install postgresql@16
brew services start postgresql@16
export PATH="$(brew --prefix postgresql@16)/bin:$PATH"
pg_isready
createdb payconnect
createdb payconnect_test
```

SQLite 서버를 `Ctrl+C`로 끝내고 같은 가상환경에서 아래 명령을 실행한다. PostgreSQL은 별도의 DB이므로 Swagger에서 결제와 환불을 다시 실행해 새 ID를 복사한다.

```bash
DATABASE_URL=postgresql+psycopg://localhost/payconnect python -m uvicorn backend.main:app
```

다른 터미널에서 `"$(brew --prefix postgresql@16)/bin/psql" -d payconnect`를 실행한다. 아래 쿼리는 행을 읽기만 한다. 첫 줄의 프롬프트에서 방금 복사한 결제 ID를 입력한다.

```sql
\prompt 'Payment ID: ' payment_id

SELECT id, amount_minor, currency, currency_exponent, status
FROM payments WHERE id = :'payment_id';

SELECT event_type, created_at FROM payment_events
WHERE payment_id = :'payment_id' ORDER BY id;

SELECT entry_type, amount_minor, currency FROM ledger_entries
WHERE payment_id = :'payment_id' ORDER BY id;
```

`\q`로 나간다. 테스트는 저장소 루트에서 실행한다. 새 터미널이면 먼저 가상환경을 다시 켠다.

```bash
source .venv/bin/activate
TEST_DATABASE_URL=postgresql+psycopg://localhost/payconnect_test python -m pytest -q tests/test_payments.py
```

예상 결과는 **3 passed**다. 테스트마다 임시 스키마를 만들고 끝나면 그 스키마만 지운다. 동시에 같은 결제를 두 번 환불해도 한 건만 장부에 기록되는 경우도 검사한다.

## 혼자 해보기

- `amount_minor`에 `12.5`를 넣으면 몇 번 응답이 나올까? 먼저 예상하고 실행한다. `422`와 결제사 거절(`201`, 상태 `failed`)의 차이를 자기 말로 설명해 본다.
- `currency`를 `USDC`, `amount_minor`를 `1250000`으로 바꿔 본다. 응답의 `currency_exponent`가 6일 때 이 금액은 1.25 USDC다. 여기서는 금액 저장 단위만 연습한다.
- 같은 ID로 환불을 한 번 더 시도한 뒤 SQL을 다시 실행한다. 장부 합계가 0이고 환불 줄이 하나인 이유를 `backend/payments/services.py`의 `refund_payment`에서 찾아본다.
