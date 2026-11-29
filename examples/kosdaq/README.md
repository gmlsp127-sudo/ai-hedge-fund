# KOSDAQ 상위 10종목 백테스트

ai-hedge-fund를 한국 주식(코스닥)에 돌리기 위한 예제입니다. 기본 데이터 소스인
Financial Datasets는 미국 주식만 다루므로, 네이버 금융 공개 API로 같은 인터페이스
(`hedge_fund/data/protocol.py`의 `DataClient`)를 구현했습니다.

## 실행

```bash
poetry install
export ANTHROPIC_API_KEY=...      # 또는 OPENAI_API_KEY 등 LLM 키 하나
poetry run python examples/kosdaq/run_kosdaq.py              # 2026-04-01 ~ 최근 거래일
poetry run python examples/kosdaq/run_kosdaq.py 2026-08-14 2026-11-25 --top 10
```

Financial Datasets 키는 필요 없습니다. 실행할 때마다 코스닥 시가총액 상위 N종목을
새로 가져오고, 결과 JSON은 `~/.hedge-fund/research/`에 저장됩니다.

## 구성

- `naver_kr.py`: 네이버 금융 데이터 클라이언트
  - 가격: 수정주가 일봉 (`api.finance.naver.com/siseJson.naver`)
  - 재무: 연간 3년, 분기 약 5개 (`m.stock.naver.com`)
  - 벤치마크: KOSDAQ / KOSPI 지수
- `kosdaq-fund.yaml`: 운용 규칙
  - 가치 팀 60%: Graham(가중치 2배), Buffett, Munger
  - 성장 팀 40%: Lynch, Druckenmiller
  - 매수 전용, 자본 1억 원, 매주 리밸런싱, 비교 기준 KOSDAQ
- `run_kosdaq.py`: 백테스트 실행 스크립트

## 데이터의 한계

- **공시 시점은 추정값입니다.** 연간 실적은 다음 해 3월 31일, 분기 실적은 분기말 +45일에
  공개된 것으로 간주합니다. 실제 잠정실적 발표는 보통 더 이릅니다.
- **TTM 재무는 일부 시점만 만들 수 있습니다.** 분기 4개가 모두 있을 때만 4분기 합으로 TTM을
  만들고, 나머지 시점은 연간 실적을 씁니다. 그래서 한 시점에 쓸 수 있는 기간이 3~5개뿐이라,
  스냅샷 최소 기간을 4에서 3으로 낮췄습니다.
- **과거 시가총액은 근사치입니다.** 수정주가에 현재 발행주식수를 곱해 계산합니다.
- **빠진 지표:** 매출총이익률, 유동비율(당좌비율로 대체), FCF, 뉴스, 내부자 거래.
- **실적 서프라이즈 전략(PEAD)은 뺐습니다.** 과거 컨센서스 데이터가 없어서 earnings-drift를
  쓸 수 없고, 그 자리에 성장 팀을 넣었습니다.
- 교육·연구용입니다. 실제 투자 판단에 쓰지 마세요.

## API 키 없이 돌리기 (세션 판단)

`--session-judge DIR`을 주면 API를 부르지 않습니다. 첫 실행은 에이전트가 보낼 프롬프트를
`DIR/prompts.jsonl`에 모으고, 그 프롬프트에 대한 판단을 `DIR/answers.json`에 넣은 뒤
다시 실행하면 실제 파이프라인이 그 판단으로 포트폴리오를 짭니다.

```bash
poetry run python examples/kosdaq/run_kosdaq.py 2026-04-01 --session-judge examples/kosdaq/session-judge
```

`session-judge/`에는 2026-04-01 ~ 2026-11-27 실행에 쓴 판단 150건(`judgments.py`,
`answers.json`)이 들어 있습니다. Claude 세션이 회사 이름과 날짜를 가린 재무 숫자만 보고
내린 판단이며, 결과 페이지는 `report/index.html`입니다. 같은 프롬프트를 API로 보내면
판단이 달라질 수 있습니다.
