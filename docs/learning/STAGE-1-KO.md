# Stage 1 실습 · £12.50 결제를 두 번 보내면 장부에는 몇 줄이 남을까?

한 가게가 결제 요청을 다시 보내는 일과 결제사가 같은 성공 알림을 다시 보내는 일을 따로 실험한다. 마지막에는 환불까지 해 보고, API에서 본 결과를 PostgreSQL의 기록과 대조한다. 이 실습은 로컬 가짜 결제사(MockProvider)를 사용한다.

## 1. 서버와 실습 창 열기

저장소 루트에서 가상환경을 활성화하고 `python -m pip install -e '.[test]'`로 설치한다. PostgreSQL 설치는 [Stage 0 Mac 설정](START-HERE-KO.md)을 참고한다. Stage 1용 데이터베이스는 터미널에서 `createdb payconnect_stage1`로 한 번 만든다. 프로젝트의 `.env`에 아래 값을 설정한다. 기존 파일이 있으면 해당 줄만 수정한다.

```dotenv
PAYCONNECT_DATABASE_URL=postgresql+psycopg://localhost/payconnect_stage1
PAYCONNECT_PROVIDER=mock
MOCK_WEBHOOK_SECRET=local-study-only-change-me
```

위 비밀값은 자기 컴퓨터에서만 쓰는 예시다. **터미널 A**에서 서버를 시작한다.

```sh
python -m uvicorn stage1.main:app --env-file .env
```

**터미널 B**에서 같은 폴더와 가상환경을 열고 실행한다.

```sh
source .venv/bin/activate
python scripts/lab.py --pause
```

`--pause`는 검증이 실패한 직후와 유효한 알림을 두 번 전달한 직후에 멈춘다. **터미널 C**에서 `psql -d payconnect_stage1`를 열고 B에 출력된 두 줄(`\set payment_id ...`, `\set event_id ...`)을 붙여 넣는다. B에서 Enter를 누를 때마다 같은 결제의 다음 결과를 볼 수 있다. 동작만 처음부터 끝까지 보려면 `python scripts/lab.py`, 결과를 JSON으로 받으려면 `python scripts/lab.py --json`을 사용한다. 매번 새 결제·이벤트 ID가 만들어진다.

PostgreSQL 설치 전에 API부터 눌러보려면 `PAYCONNECT_DATABASE_URL=sqlite:///./payconnect-stage1.db`로 설정해도 된다. 이 페이지의 `psql` 실습은 PostgreSQL을 선택했을 때를 기준으로 한다.

## 2. 같은 키인데 언제 201이고 언제 409일까?

`POST /payments`에 `amount_minor: 1250`, `currency: "GBP"`, `mock_outcome: "processing"`을 보낸다. 1250은 펜스 단위의 £12.50이다. `X-API-Key`는 어느 가게인지 식별하고, `Idempotency-Key`는 그 가게의 결제 요청 한 건을 식별한다.

| 재시도 | 직접 예상할 것 | 실습에서 확인하는 결과 |
|---|---|---|
| 같은 가게, 같은 키, 1250펜스 | 결제 ID가 바뀔까? | 원래 ID와 같은 응답, HTTP 201 |
| 같은 가게, 같은 키, 1300펜스 | 새 금액을 처리해도 될까? | HTTP 409. 기존 요청과 내용이 다르다 |
| 다른 가게, 같은 키 | 다른 가게 결과가 노출될까? | 별도의 결제 ID. 원래 가게 결제 조회는 HTTP 404 |

실습이 끝나면 B에 출력된 `\set create_idempotency_key ...` 줄도 C에 붙여 넣고 확인한다.

```sql
SELECT merchant_id, payment_id, status
FROM s1_idempotency
WHERE key = :'create_idempotency_key'
ORDER BY merchant_id;
```

**예상 결과:** `m_01`과 `m_02`에 각각 한 줄, 서로 다른 결제 ID가 나온다. 두 가게를 합쳐 한 줄로 줄이면 어떤 문제가 생길지 생각해 보자. 이 조건은 [DB 모델](../../stage1/db.py)의 `UniqueConstraint("merchant_id", "key")`에서 찾을 수 있다.

## 3. 서명이 틀렸는데 JSON 내용은 정상일 수 있을까?

실습 코드는 성공 알림의 원본 바이트에 서명한 뒤, 첫 전송에서만 끝에 공백 하나를 덧붙인다. JSON을 해석하면 같은 내용이지만 수신한 바이트로 다시 계산한 서명은 다르다. 첫 번째 정지점에서 실행한다.

```sql
SELECT status FROM s1_payments WHERE id = :'payment_id';

SELECT COUNT(*) AS saved_deliveries
FROM s1_webhook_inbox
WHERE provider = 'mock' AND event_id = :'event_id';

SELECT COUNT(*) AS money_entries
FROM s1_ledger_entries WHERE payment_id = :'payment_id';
```

**예상 결과:** HTTP 400, `processing`, 수신함 0건, 장부 0줄. 이미 만든 결제와 그 생성 이력은 남는다. [서명 코드](../../stage1/signatures.py)의 입력은 타임스탬프, 점 한 개, 원본 바이트다. JSON을 먼저 파싱해 다시 직렬화하면 공백이나 키 순서가 달라질 수 있다.

## 4. 성공 알림을 두 번 보낸 뒤 환불하면?

B에서 Enter를 누르면 같은 이벤트 ID를 담은 유효한 알림이 두 번 전달된다. 다음 쿼리를 두 번째 정지점과 환불 후에 각각 실행한다.

```sql
SELECT provider, event_id, status, attempts
FROM s1_webhook_inbox WHERE event_id = :'event_id';

SELECT kind, source FROM s1_payment_events
WHERE payment_id = :'payment_id' ORDER BY id;

SELECT kind, amount_minor, currency FROM s1_ledger_entries
WHERE payment_id = :'payment_id' ORDER BY id;

SELECT COUNT(*) AS entries, COALESCE(SUM(amount_minor), 0) AS net_minor
FROM s1_ledger_entries WHERE payment_id = :'payment_id';
```

| 관찰 시점 | 수신함의 성공 알림 | 장부 기록 | 합계 |
|---|---|---|---|
| 서명이 틀린 직후 | 0건 | 없음 | 0 |
| 유효한 성공 알림을 두 번 보낸 뒤 | 1건 | `capture +1250` | 1250 |
| 환불 요청도 같은 키로 다시 보낸 뒤 | 같은 성공 알림 1건 | `capture +1250`, `refund −1250` | 0 |

`payment.created`는 “요청이 들어왔다”라는 사실이다. 그 시점에 장부까지 +1250으로 쓰면 아직 처리 중인 돈을 받은 것으로 잡게 된다. 환불 후에도 기존 `capture`는 남는다. 합계만 보는 경우와 원래 결제·환불 두 줄을 보는 경우에 설명할 수 있는 내용이 어떻게 다른지 확인해 보자.

## 5. 코드 읽는 순서

1. [실습 스크립트](../../scripts/lab.py)의 `run_lab`에서 요청 순서와 같은 키를 다시 쓰는 두 지점을 찾는다.
2. [Stage 1 앱](../../stage1/main.py)에서 `POST /payments`가 연결된 모듈을 따라간다. 같은 키에 다른 금액이 들어올 때 결제사를 다시 부르기 전에 응답을 결정하는 지점을 찾는다.
3. [DB 모델](../../stage1/db.py)에서 `s1_idempotency`와 `s1_ledger_entries`의 고유 제약을 비교한다. 각각의 보호 대상이 무엇인지 적는다.
4. [서명 검증](../../stage1/signatures.py)과 [수신 처리](../../stage1/webhooks.py)를 차례로 읽는다. “비밀값을 모르는 요청”과 “진짜 결제사가 실수로 다시 보낸 요청”은 어디서 갈라지는가?
5. 마지막으로 `scripts/lab.py`의 1250과 기대 장부 금액을 같이 바꿔 실행해 본다. 새 실행에서 다른 결제 ID가 생긴 이유와 한 번의 실행 안에서 같은 ID가 돌아오는 이유를 각각 설명해 본다.

## 5. 완성 코드를 덮고 혼자 다시 해보기

1. **SQL** · 환불된 £12.50 결제 ID를 골라 빈 편집기에 쿼리를 직접 쓴다. 결제 한 줄, 알림 한 건, 장부 두 줄을 각각 조회하고 한 통화 안에서 장부의 순액을 계산해 본다. 서로 다른 통화가 섞인 합계가 왜 의미 없는지도 설명해 본다.
2. **웹훅** · 실습 코드를 보지 않고 ‘어떤 바이트에 서명하는가’, ‘누가 어떤 ID를 발급하는가’, ‘어디에서 두 번째 처리를 막는가’를 세 문장으로 적는다. 같은 이벤트가 두 번 도착했을 때의 예상 HTTP 응답과 DB 행 수를 먼저 적고 실습으로 확인한다.
3. **Python** · 별도 연습 브랜치에서 기존 상태 조회 엔드포인트를 직접 다시 작성해 본다. 같은 가게의 ID로 조회할 때와 다른 가게의 키로 조회할 때의 결과를 테스트한다. 그다음 완성 코드와 비교한다.

누군가 “결제 요청은 두 번 왔고 성공 알림도 두 번 왔는데 왜 £12.50만 기록됐나요?”라고 물으면, 실제 SQL 결과와 테스트 하나를 열어 설명해 보자.
