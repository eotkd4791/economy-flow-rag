"use strict";

const $ = (id) => document.getElementById(id);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const EXAMPLES = [
  "최근 FOMC 결정문에서 금리 결정 이유를 요약해줘",
  "삼성전자 최근 공시에서 눈에 띄는 내용을 알려줘",
  "SK하이닉스 사업보고서의 주요 위험 요인을 정리해줘",
  "미국 CPI와 실업률 흐름이 기준금리 결정과 어떻게 이어졌는지 설명해줘",
];
const LOCKED = "실패한 질문이 남아 이 대화는 새 질문을 받을 수 없으니, 새 대화에서 다시 시도하세요.";
const MOVES_TEXT = "\n\n저장된 시세로 계산한 이슈 전후 등락";
const CAVEAT = "저장된 시세로 계산한 값이며 인과관계를 뜻하지 않습니다.";
const percent = new Intl.NumberFormat("ko-KR", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  signDisplay: "exceptZero",
});

let threadId = null;
let busy = false;

function h(tag, className, text, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  node.append(...children);
  return node;
}

function newId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function announce(text) {
  $("announce").textContent = text;
}

async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    return { network: true };
  }
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  return { ok: response.ok, status: response.status, data, code: data?.error?.code };
}

function setBusy(value) {
  busy = value;
  $("log").setAttribute("aria-busy", String(value));
  for (const id of ["send", "new-thread", "logout"]) $(id).disabled = value;
}

function setThread(id) {
  threadId = id;
  const url = id ? `?thread=${id}` : location.pathname;
  history.replaceState(null, "", url);
}

function showLogin() {
  $("chat").hidden = true;
  $("login").hidden = false;
  $("new-thread").hidden = true;
  $("logout").hidden = true;
  $("token").focus();
}

function showChat() {
  $("login").hidden = true;
  $("chat").hidden = false;
  $("new-thread").hidden = false;
  $("logout").hidden = false;
}

function clearError() {
  document.querySelector(".error")?.remove();
}

function showError(text, actions) {
  clearError();
  const buttons = actions.map(([label, run]) => {
    const button = h("button", "button", label);
    button.type = "button";
    button.addEventListener("click", run);
    return button;
  });
  const box = h("div", "error", null, h("p", null, text), h("div", "error-actions", null, ...buttons));
  box.setAttribute("role", "alert");
  $("log").append(box);
  box.scrollIntoView({ block: "nearest" });
}

function resetThread(question) {
  setThread(null);
  $("log").replaceChildren();
  $("empty").hidden = false;
  $("question").value = question ?? "";
  $("question").focus();
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

function withMarkers(text, citations) {
  return citations.reduce((out, c, i) => out.split(`[${c.chunk_id}]`).join(`[${i + 1}]`), text);
}

function citationsNode(citations) {
  const list = h("ol");
  for (const c of citations) {
    const meta = [c.publisher, c.published_at];
    if (c.page != null) meta.push(`${c.page}쪽`);
    if (c.locator) meta.push(c.locator);
    const item = h("li", null, null, h("span", "cite-meta", meta.join(" · ")), h("q", null, c.quote));
    const href = safeUrl(c.source_url);
    if (href) {
      const link = h("a", null, "원문 보기", h("span", "sr-only", ` (${c.publisher} ${c.published_at})`));
      link.href = href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      item.append(link);
    }
    list.append(item);
  }
  return h("section", "citations", null, h("h3", null, `근거 ${citations.length}건`), list);
}

function signed(value, unit) {
  return value == null ? "-" : `${percent.format(Number(value))}${unit}`;
}

function moveRow(move) {
  const span = h("span", "sub", `${move.horizon}거래일 · 비교 ${move.benchmark}`);
  const head = h("th", null, move.instrument, span);
  head.scope = "row";
  if (move.base_date && move.end_date) head.append(h("span", "sub", `${move.base_date} → ${move.end_date}`));
  if (move.unavailable_reason) {
    const cell = h("td", "unavailable", `계산하지 못했습니다: ${move.unavailable_reason}`);
    cell.colSpan = 3;
    return h("tr", null, null, head, cell);
  }
  return h(
    "tr",
    null,
    null,
    head,
    h("td", "num", signed(move.return_pct, "%")),
    h("td", "num", signed(move.benchmark_return_pct, "%")),
    h("td", "num", signed(move.excess_pct_point, "%p")),
  );
}

function movesNode(moves) {
  const groups = new Map();
  for (const move of moves) {
    const key = move.issue_id ?? "";
    groups.set(key, [...(groups.get(key) ?? []), move]);
  }
  const section = h("section", "moves", null, h("h3", null, "이슈 전후 등락"));
  for (const group of groups.values()) {
    const title = group[0].issue_title;
    const date = group[0].issue_date;
    const caption = h("caption", null, title ? `${title}${date ? ` (${date})` : ""}` : "이슈 전후 등락");
    const head = h("tr", null, null, ...["종목", "수익률", "지수", "초과"].map((name) => {
      const cell = h("th", null, name);
      cell.scope = "col";
      return cell;
    }));
    const wrap = h("div", "table-wrap", null, h("table", null, null, caption, h("thead", null, null, head), h("tbody", null, null, ...group.map(moveRow))));
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", title ?? "이슈 전후 등락");
    section.append(wrap);
  }
  section.append(h("p", "caveat", CAVEAT));
  return section;
}

function answerNode(response) {
  const box = h("div", "answer", null, h("span", "sr-only", "답변: "));
  const citations = response.citations ?? [];
  if (response.status === "insufficient_evidence") {
    box.append(h("p", "notice", "저장된 자료에서 충분한 근거를 찾지 못했습니다. 회사명, 기간, 출처를 구체적으로 적어 다시 질문하세요."));
  } else {
    const body = response.market_moves?.length ? response.answer.split(MOVES_TEXT)[0] : response.answer;
    box.append(h("p", "answer-text", withMarkers(body, citations)));
  }
  if (citations.length) box.append(citationsNode(citations));
  if (response.market_moves?.length) box.append(movesNode(response.market_moves));
  return box;
}

function questionNode(question) {
  const text = question ?? "질문이 저장되기 전의 대화입니다.";
  return h("p", "question", null, h("span", "sr-only", "질문: "), document.createTextNode(text));
}

function renderTurns(turns) {
  for (const turn of turns) {
    $("log").append(h("article", "turn", null, questionNode(turn.question), answerNode(turn.response)));
  }
}

function failure(result) {
  if (result.network) {
    return { text: "서버에 연결하지 못했습니다. 서버가 실행 중인지 확인한 뒤 다시 시도하세요.", retry: "same" };
  }
  switch (result.code) {
    case "DEPENDENCY_UNAVAILABLE":
      return {
        text:
          result.status === 504
            ? "모델이 제한 시간 안에 답하지 못했습니다."
            : "모델 서비스에 연결하지 못했습니다. 로컬 모델 서버가 켜져 있는지 확인하세요.",
        retry: "fresh",
      };
    case "DATABASE_UNAVAILABLE":
      return { text: "데이터베이스에 연결하지 못했습니다. PostgreSQL이 실행 중인지 확인한 뒤 다시 시도하세요.", retry: "same" };
    case "CONFLICT":
      return {
        text: "이 대화가 이전 질문을 처리 중이거나, 이전 질문이 실패해 잠겨 있습니다. 잠시 뒤 다시 시도하거나 새 대화에서 질문하세요.",
        retry: "both",
      };
    case "FORBIDDEN":
      return { text: "이 주소에서는 요청이 허용되지 않습니다. 서버를 연 주소로 다시 접속하세요.", retry: null };
    default:
      return {
        text: "서버에서 문제가 생겼습니다.",
        retry: "fresh",
      };
  }
}

async function send(question, requestId = newId()) {
  if (busy) return;
  setBusy(true);
  clearError();
  $("empty").hidden = true;
  $("question").value = "";
  $("question").focus();
  const loading = h("p", "loading", "답변을 찾는 중입니다. 최대 2분까지 걸릴 수 있습니다.");
  const turn = h("article", "turn", null, questionNode(question), loading);
  $("log").append(turn);
  turn.scrollIntoView({ block: "start" });
  announce("답변을 찾는 중입니다.");
  try {
    let result = null;
    if (!threadId) {
      result = await api("POST", "/threads");
      if (result.ok) setThread(result.data.id);
    }
    if (threadId) result = await api("POST", `/threads/${threadId}/messages`, { request_id: requestId, question });
    if (result.ok) {
      loading.replaceWith(answerNode(result.data));
      const count = result.data.citations?.length ?? 0;
      announce(
        result.data.status === "insufficient_evidence"
          ? "근거가 부족해 답하지 못했습니다."
          : `답변이 도착했습니다. 근거 ${count}건. ${result.data.answer.split(MOVES_TEXT)[0]}`,
      );
      turn.scrollIntoView({ block: "start" });
      return;
    }
    announce("");
    turn.remove();
    handleSendFailure(result, question, requestId);
  } finally {
    setBusy(false);
  }
}

function handleSendFailure(result, question, requestId) {
  const retryFresh = () => {
    resetThread();
    send(question, requestId);
  };
  const retrySame = () => send(question, requestId);
  const restore = () => {
    $("question").value = question;
    $("question").focus();
  };
  if (result.code === "UNAUTHORIZED") {
    restore();
    showLogin();
  } else if (result.code === "NOT_FOUND") {
    showError("이 대화를 찾을 수 없습니다. 삭제되었거나 다른 계정의 대화일 수 있습니다.", [
      ["새 대화 시작", () => resetThread(question)],
    ]);
  } else if (result.code === "INVALID_INPUT") {
    restore();
    showError("질문은 1자 이상 2,000자 이하로 입력해야 합니다. 질문을 고쳐 다시 보내세요.", []);
  } else {
    const info = failure(result);
    const actions = [];
    if (info.retry === "same" || info.retry === "both") actions.push(["다시 시도", retrySame]);
    if (info.retry === "fresh" || info.retry === "both") actions.push(["새 대화에서 다시 시도", retryFresh]);
    showError(info.retry === "fresh" ? `${info.text} ${LOCKED}` : info.text, actions);
  }
}

async function start() {
  const param = new URLSearchParams(location.search).get("thread");
  threadId = param && UUID.test(param) ? param : null;
  $("log").replaceChildren();
  const result = threadId ? await api("GET", `/threads/${threadId}`) : await api("GET", "/preferences");
  if (result.code === "UNAUTHORIZED") return showLogin();
  showChat();
  if (result.ok) {
    const turns = threadId ? result.data.turns : [];
    $("empty").hidden = turns.length > 0;
    renderTurns(turns);
    return;
  }
  $("empty").hidden = true;
  if (result.code === "NOT_FOUND") {
    setThread(null);
    showError("이 대화를 찾을 수 없습니다. 삭제되었거나 다른 계정의 대화일 수 있습니다.", [
      ["새 대화 시작", () => resetThread()],
    ]);
  } else {
    showError(failure(result).text, [["다시 시도", start]]);
  }
}

async function login(event) {
  event.preventDefault();
  const input = $("token");
  const error = $("token-error");
  const token = input.value;
  if (!token) {
    error.textContent = "토큰을 입력하세요.";
    input.setAttribute("aria-invalid", "true");
    return input.focus();
  }
  const result = await api("POST", "/session", { token });
  input.value = "";
  if (result.ok) {
    error.textContent = "";
    input.removeAttribute("aria-invalid");
    await start();
    $("question").focus();
    return;
  }
  error.textContent = result.network
    ? "서버에 연결하지 못했습니다. 서버가 실행 중인지 확인한 뒤 다시 시도하세요."
    : "토큰이 맞지 않습니다. 설정한 토큰을 다시 확인해 입력하세요.";
  input.setAttribute("aria-invalid", "true");
  input.focus();
}

async function logout() {
  const result = await api("DELETE", "/session");
  if (!result.ok) {
    showError("로그아웃하지 못했습니다. 연결을 확인한 뒤 다시 시도하세요.", [["다시 시도", logout]]);
    return;
  }
  $("log").replaceChildren();
  $("question").value = "";
  showLogin();
}

function submitQuestion() {
  const question = $("question").value.trim();
  if (question) send(question);
}

for (const text of EXAMPLES) {
  const button = h("button", null, text);
  button.type = "button";
  button.addEventListener("click", () => send(text));
  $("examples").append(h("li", null, null, button));
}
$("login-form").addEventListener("submit", login);
$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  submitQuestion();
});
$("question").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    submitQuestion();
  }
});
$("new-thread").addEventListener("click", () => resetThread());
$("logout").addEventListener("click", logout);
start();
