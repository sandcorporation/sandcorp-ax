// 화면 안 확인 상자: Esc 는 「그만두기」와 같다.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const cancel = document.querySelector("[data-esc]");
  if (cancel) {
    event.preventDefault();
    cancel.click();
  }
});

// 서버가 그린 값과 지금 값이 다른가 — 저장한 것과 다르게 사람(또는 되살리기)이 고친 칸이다.
const drawnValue = (el) => {
  if (el.tagName !== "SELECT") return el.defaultValue;
  const options = [...el.options];
  return (options.findLast((o) => o.defaultSelected) ?? options[0])?.value ?? "";
};
const changed = (el) =>
  el.type === "checkbox" || el.type === "radio" ? el.checked !== el.defaultChecked : el.value !== drawnValue(el);
// 이 파일은 늦게 올 수 있어 그 전에 고른 칸은 change 가 이미 지나갔다(이슈 482). 고친 칸만 한 번 맞춘다 —
// 안 고친 칸까지 부르면 저장된 값이 지워진다. 사건은 보내지 않는다(남겨 둔 값을 덮지 않게).
const onEarlyPick = (selector, apply) =>
  document.addEventListener("DOMContentLoaded", () => {
    for (const el of document.querySelectorAll(selector)) if (changed(el)) apply(el);
  });

// 동작 뒤 초점은 web/base.html 끝의 인라인 스크립트가 옮긴다 — 이 파일은 늦게 올 수 있다(이슈 202).

// 주문 카드 폼에는 옆 거래처 패널에서 고른 곳을 `panel-` 이름으로 함께 보낸다 — 「확인」이 비우지 않게(이슈 432)
document.addEventListener("formdata", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.classList.contains("ax-draft")) return;
  const panel = form.parentElement.querySelector(":scope > form.ax-cust");
  if (!panel) return;
  for (const name of ["candidate", "other", "same_code"]) {
    // 후보가 하나뿐인 숨은 칸은 사람이 고른 것이 아니다
    const value = panel.querySelector(`[name="${name}"]:checked, select[name="${name}"]`)?.value;
    if (value) event.formData.append(`panel-${name}`, value);
  }
});

// 패널의 두 고르기는 마지막에 고른 쪽이 선다 — 둘이 함께 남으면 확인이 막힌 채 풀 길이 없다(이슈 432)
document.addEventListener("change", (event) => {
  const input = event.target;
  const panel = input.closest?.("form.ax-cust");
  if (!panel) return;
  if (input.name === "candidate" && input.checked) {
    const other = panel.querySelector('select[name="other"]');
    if (other) other.value = "";
  } else if (input.name === "other" && input.value) {
    for (const radio of panel.querySelectorAll('input[type="radio"][name="candidate"]')) radio.checked = false;
  }
});

// 버리기의 「남은 줄 확인함」에서 Enter 는 보내지 않는다 — 이 폼의 첫 단추는 「장부에 쓰기」다(이슈 460)
document.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches?.('form.ax-cust [name="seen-missed"]')) event.preventDefault();
});

// 거래처 단추는 옆의 주문 칸 값도 함께 보낸다 — 고친 것이 되돌아가지 않게(이슈 378)
document.addEventListener("formdata", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.classList.contains("ax-cust")) return;
  const draft = form.closest(".ax-draft")?.querySelector("form.ax-draft");
  if (!draft) return;
  for (const [name, value] of new FormData(draft)) {
    if (name !== "csrfmiddlewaretoken") event.formData.append(name, value);
  }
});

// 처리를 바꾸면 그 처리에만 쓰는 칸(data-kinds)을 바로 보이거나 숨긴다.
const showKind = (select) => {
  if (!select.form) return;
  for (const box of select.form.querySelectorAll("[data-kinds]")) {
    box.hidden = box.disabled = !box.dataset.kinds.split(" ").includes(select.value);
  }
  const ok = select.form.querySelector("[data-ok-labels]");
  if (ok) ok.querySelector("[data-ok-text]").textContent = JSON.parse(ok.dataset.okLabels)[select.value] || "확인";
  // 저절로 채운 배송일은 새 주문에만 쓴다 — 다른 처리로 바꾸면 비운다(이슈 372)
  const date = select.form.querySelector("[data-guessed]");
  if (!date) return;
  if (select.value === "order") date.value ||= date.dataset.guessed;
  else if (date.value === date.dataset.guessed) date.value = "";
};
document.addEventListener("change", (event) => {
  const select = event.target;
  if (select instanceof HTMLSelectElement && select.name === "kind") showKind(select);
});
onEarlyPick('select[name="kind"]', showKind);

// 배송일 물음에서 고른 날은 날짜 칸에 적고, 날짜 칸을 고치면 고른 표시를 맞춘다.
document.addEventListener("change", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || !input.form) return;
  const date = input.form.querySelector('input[name="delivery_date"]');
  if (!date) return;
  // 되살리기(아래)는 안 고른 보기에도 change 를 보낸다 — 고른 것만 날짜 칸에 적는다
  if (input.name === "ask-date" && input.checked) date.value = input.value;
  else if (input === date) {
    for (const radio of input.form.querySelectorAll('input[name="ask-date"]')) {
      radio.checked = radio.value === date.value;
    }
  }
  // 날이 들어가면 못 읽은 말의 경고를 거두고 물음과의 연결도 끊는다
  const note = input.form.querySelector('[id$="-date-ask-w"]');
  if (!note) return;
  note.hidden = Boolean(date.value);
  if (date.value) note.closest("fieldset").removeAttribute("aria-describedby");
  else note.closest("fieldset").setAttribute("aria-describedby", note.id);
});

// 처리 바꾸기 단추(data-set-kind): 처리 칸을 그 값으로 바꾼다(위 change 처리가 칸·단추 글을 맞춘다).
document.addEventListener("click", (event) => {
  const button = event.target instanceof Element && event.target.closest("[data-set-kind]");
  if (!button || !button.form) return;
  const select = button.form.querySelector('select[name="kind"]');
  select.value = button.dataset.setKind;
  select.dispatchEvent(new Event("change", { bubbles: true }));
  select.focus();
});

// 품목을 바꾸면 그 줄의 단가(참고)를 단가표 값으로 바꾼다.
const isCode = (el) => el instanceof HTMLSelectElement && el.name.startsWith("code-");
const showPrice = (select) => {
  const out = select.closest(".ax-line")?.querySelector("[data-list-price]");
  if (!out) return;
  const price = [...select.options].find((o) => o.value === select.value && o.dataset.price)?.dataset.price;
  out.textContent = price || "없음";
  out.parentElement.className = price ? "ax-muted" : "sc-tone-warning";
};
document.addEventListener("change", (event) => {
  if (isCode(event.target)) showPrice(event.target);
});
onEarlyPick('select[name^="code-"]', showPrice);

// 빈 단위 칸은 고른 품목의 단위로 채운다. 읽었거나 직원이 적은 단위는 덮지 않는다 — 「4롤」이 「4포」가 된다(이슈 432).
// 채웠다는 표시는 폼의 `auto-` 칸에 싣는다 — 다시 그린 화면에서도 품목을 따라간다(이슈 465).
const autoMark = (unit) => unit.form?.elements.namedItem(unit.name.replace("unit-", "auto-"));
const fillUnit = (select, restored = false) => {
  const unit = select.form?.elements.namedItem(select.name.replace("code-", "unit-"));
  const mark = unit && autoMark(unit);
  if (!mark) return;
  const own = [...select.options].find((o) => o.value === select.value && o.dataset.unit)?.dataset.unit ?? "";
  // 되살리기(이슈 422)가 다시 넣은 값이 그 품목의 단위면 채운 값으로 본다 — 품목을 또 바꾸면 따라간다
  if (restored && unit.value === own && unit.value !== unit.defaultValue) mark.value = own;
  if (unit.value && unit.value !== mark.value) return;
  unit.value = mark.value = own;
};
document.addEventListener("change", (event) => {
  if (isCode(event.target)) fillUnit(event.target, !event.isTrusted);
});
onEarlyPick('select[name^="code-"]', fillUnit);
document.addEventListener("input", (event) => {
  const mark = event.target.name?.startsWith("unit-") && autoMark(event.target);
  if (mark) mark.value = "";
});

// 거래처를 고르면 「기존 주문」 후보를 그 거래처의 것으로 바로 바꾼다(고르기 전엔 거래처 후보들).
const showLinks = (input) => {
  const form = input.form;
  if (!form) return;
  const box = form.querySelector("[data-links]");
  if (!box) return;
  const other = form.querySelector('[name="customer_other"]');
  const picked =
    (other && other.value) ||
    (form.querySelector('[name="customer"]:checked') || {}).value ||
    (form.querySelector('select[name="customer"]') || {}).value ||
    "";
  const pool = picked ? [picked] : box.dataset.links.split(" ").filter(Boolean);
  let shown = 0;
  for (const label of box.querySelectorAll("[data-customer]")) {
    const on = pool.includes(label.dataset.customer);
    const check = label.querySelector("input");
    label.hidden = !on;
    check.disabled = !on;
    if (!on) check.checked = false;
    shown += on ? 1 : 0;
  }
  box.querySelector("[data-link-count]").textContent = shown ? ` · 후보 ${shown}건` : "";
  box.querySelector("[data-link-empty]").hidden = shown > 0;
};
document.addEventListener("change", (event) => {
  if (["customer", "customer_other"].includes(event.target.name)) showLinks(event.target);
});
onEarlyPick('[name="customer"], [name="customer_other"]', showLinks);

// 바꾸면 바로 저장하는 체크칸(data-submit).
document.addEventListener("change", (event) => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.hasAttribute("data-submit") && input.form) input.form.requestSubmit();
});

// 알림 닫기: 초점이 문서 처음으로 떨어지지 않게 본문에 둔다.
document.addEventListener("click", (event) => {
  const button = event.target instanceof Element && event.target.closest("[data-close-toast]");
  if (!button) return;
  button.closest("[data-toast]").remove();
  document.querySelector("main").focus({ preventScroll: true });
});

// 인쇄 단추(data-print): 브라우저 인쇄 창을 연다.
document.addEventListener("click", (event) => {
  if (event.target instanceof Element && event.target.closest("[data-print]")) window.print();
});

// AI 후보 채움(워커)이 끝나면 상태 줄(role=status)을 바꿔 알린다. 쪽은 다시 그리지 않는다.
document.addEventListener("DOMContentLoaded", () => {
  const box = document.querySelector("[data-ai-poll]");
  if (!box) return;
  const poll = async () => {
    try {
      const response = await fetch(box.dataset.aiPoll, { headers: { Accept: "application/json" } });
      if (response.ok && (await response.json()).working === 0) {
        box.querySelector("[data-ai-text]").textContent = "AI 후보를 다 찾았습니다";
        // 목록 줄의 「AI 후보 찾는 중」 배지도 끝난 것으로 바꾼다(줄 낭독 이름 포함).
        for (const badge of document.querySelectorAll("[data-ai-working]")) {
          const before = badge.textContent;
          badge.textContent = "AI 확인 끝";
          badge.removeAttribute("data-ai-working");
          const row = badge.closest("a[aria-label]");
          if (row) row.setAttribute("aria-label", row.getAttribute("aria-label").replace(before, "AI 확인 끝"));
        }
        return;
      }
    } catch {
      // 연결이 잠깐 끊겨도 다음 차례에 다시 묻는다.
    }
    setTimeout(poll, 3000);
  };
  setTimeout(poll, 3000);
});

// 읽는 중(data-read-poll): 열어 둔 잠긴 건이 다음 단계로 가면 다시 그린다. 다른 건을 고치는 중이면
// 상태 줄만 바꾼다.
document.addEventListener("DOMContentLoaded", () => {
  const box = document.querySelector("[data-read-poll]");
  if (!box) return;
  const before = JSON.parse(document.getElementById("reading-now").textContent);
  const open = box.dataset.openCase;
  const poll = async () => {
    try {
      const response = await fetch(box.dataset.readPoll, { headers: { Accept: "application/json" } });
      if (response.ok) {
        const now = (await response.json()).reading;
        if (open && now[open] !== before[open]) {
          location.replace(`${location.pathname}?m=${open}`);
          return;
        }
        if (!Object.keys(now).length) {
          box.querySelector("[data-read-text]").textContent = "다 읽었습니다";
          return;
        }
      }
    } catch {
      // 연결이 잠깐 끊겨도 다음 차례에 다시 묻는다.
    }
    setTimeout(poll, 2000);
  };
  setTimeout(poll, 2000);
});

// 좁은 화면 메뉴(data-open): 이름·남은 수가 보이는 서랍을 연다.
document.addEventListener("click", (event) => {
  const opener = event.target instanceof Element && event.target.closest("[data-open]");
  if (!opener) return;
  const drawer = document.getElementById(opener.dataset.open);
  if (drawer instanceof HTMLDialogElement) drawer.showModal();
});

// 복사 단추(data-copy): 값을 클립보드에 넣고 화면 낭독기에 「복사했습니다」. 못 넣으면 못 했다고 말한다.
document.addEventListener("click", async (event) => {
  const button = event.target instanceof Element && event.target.closest("[data-copy]");
  if (!button) return;
  let copied = true;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
  } catch {
    copied = false; // 값은 화면에 있다 — 직접 고르게 한다.
  }
  const said = copied ? "복사했습니다" : "복사하지 못했습니다. 값을 직접 선택해 복사하세요";
  const live = document.querySelector("[data-say]");
  if (live) {
    live.textContent = "";
    requestAnimationFrame(() => {
      live.textContent = said;
    });
  }
  button.textContent = copied ? "복사함" : "복사 실패";
  button.title = copied ? "" : said;
});

// 받기 경로를 바꾸면 그 경로에만 쓰는 칸(data-route — 연결 메일함의 폴더)을 바로 보이거나 숨긴다.
// 스크립트가 없으면 칸은 늘 보여 한 번 저장으로 끝난다.
const showRouteFields = (form) => {
  const picked = form.querySelector('input[name="mail_route"]:checked');
  if (!picked) return;
  for (const box of form.querySelectorAll("[data-route]")) box.hidden = box.dataset.route !== picked.value;
};
document.addEventListener("change", (event) => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.name === "mail_route" && input.form) showRouteFields(input.form);
});
document.addEventListener("DOMContentLoaded", () => {
  for (const box of document.querySelectorAll("[data-route]")) if (box.closest("form")) showRouteFields(box.closest("form"));
});

// 연결 칸을 바꾸면 그 연결의 범위 글·폴더 칸(후보·받기 권한 단추)과 받기 경로 「연결 메일함」의
// 꺼짐·까닭 글(`block`)을 바로 다시 그린다. 연결마다의 칸은 화면이 `.mb-inlet` 안 JSON 으로
// 싣는다 — 저장 오류 뒤에도 새로고침 없이 고른다. 이미 골라 둔 경로는 끄지 않는다(서버와 같은 법).
const showMailbox = (select) => {
  if (!select.form) return;
  const box = select.form.querySelector(".mb-inlet");
  const scope = document.getElementById(select.getAttribute("aria-describedby"));
  const data = box && JSON.parse(box.querySelector('script[type="application/json"]').textContent);
  const view = data && data[select.value];
  if (scope && scope.classList.contains("sc-field-error")) {
    // 앞 저장의 오류 글은 연결을 바꾸면 그 칸에서 사라진다.
    scope.className = "sc-field-hint";
    scope.removeAttribute("role");
    select.removeAttribute("aria-invalid");
  }
  if (scope && scope.classList.contains("sc-field-hint") && data) scope.textContent = view ? view.scope : "";
  if (!view) return;
  const route = select.form.querySelector('input[name="mail_route"][value="mailbox"]');
  const label = route && route.closest("label"); // 길이 하나뿐이면 라디오가 아니라 hidden 이라 label 이 없다
  const why = label && label.querySelector("[data-inlet-block]");
  if (route && why && !route.checked) {
    route.disabled = Boolean(view.block);
    why.textContent = view.block;
    why.hidden = !view.block;
  }
  box.querySelector('[data-inlet="read"]').hidden = !view.needs_read;
  box.querySelector('[data-inlet="pick"]').hidden = view.needs_read;
  const folder = box.querySelector('select[name="folder"]');
  const picked = folder.value || folder.dataset.picked;
  folder.replaceChildren(
    new Option(view.folders.length ? "고르세요" : view.empty, ""),
    ...view.folders.map(([id, name]) => new Option(name, id, false, id === picked)),
  );
  folder.disabled = !view.folders.length;
  folder.removeAttribute("aria-invalid");
  const note = document.getElementById(folder.getAttribute("aria-describedby"));
  note.className = "sc-field-hint";
  note.removeAttribute("role");
  note.textContent = view.hint;
  box.querySelector("[data-truncated]").hidden = !view.truncated;
};
document.addEventListener("change", (event) => {
  const select = event.target;
  if (select instanceof HTMLSelectElement && select.name === "mailbox") showMailbox(select);
});
onEarlyPick('select[name="mailbox"]', showMailbox);

// 장부 칸 맞추기: 종류를 바꾸면 그 시트의 모형 칸 후보를 바꾸고 고른 것을 비운다. 모형 칸을 고르면
// 출처가 「관리자」가 된다. 머리 줄 번호를 바꾸면 그 시트를 다시 읽게 한다(고른 것·초점은 그대로).
// 읽기나 AI 제안을 기다리는 동안은 상태를 되묻고, 끝나면 고른 것·초점을 둔 채 새로 그린다.
const LEDGER_POLL_MS = 1000; // 머리 줄 읽기
const LEDGER_AI_POLL_MS = 3000; // AI 제안만 기다릴 때
const LEDGER_POLL_LIMIT = 60;
let ledgerPolling = false;
let ledgerReading = false;

const ledgerValues = (form) => new URLSearchParams([...new FormData(form)].filter(([, value]) => typeof value === "string")).toString();

// 새로 그리면 시트 차례(이름의 번호)가 바뀔 수 있다 — 초점은 탭·맞춰져 있던 종류로 찾는다.
function ledgerFocus(form) {
  const el = document.activeElement;
  if (!form.contains(el) || !el.name) return null;
  const sheet = el.closest("[data-sheet]");
  const at = (head) => sheet.querySelector(`input[name^="${head}_"]`).value;
  return { name: el.name, value: el.value, tab: sheet && at("tab"), was: sheet && at("was") };
}

function ledgerRefocus(form, focus) {
  if (!focus) return;
  if (focus.tab === null) {
    const same = [...form.querySelectorAll(`[name="${CSS.escape(focus.name)}"]`)];
    (same.find((el) => el.value === focus.value) || same[0])?.focus();
    return;
  }
  const sheets = [...form.querySelectorAll("[data-sheet]")].filter((s) => s.querySelector('input[name^="tab_"]').value === focus.tab);
  const sheet = sheets.find((s) => s.querySelector('input[name^="was_"]').value === focus.was) || sheets[0];
  if (!sheet) return;
  const index = sheet.querySelector('input[name^="tab_"]').name.split("_")[1];
  sheet.querySelector(`[name="${CSS.escape(focus.name.replace(/_\d+/, `_${index}`))}"]`)?.focus();
}

// 화면 주소가 아니라 폼의 주소로 묻는다 — 올리기 오류 화면의 주소(…/upload/)는 고르던 값을 모르는
// 올리기로 받는다. 이름이 "action" 인 단추가 form.action 을 가려 속성을 읽는다.
const ledgerUrl = (form) => form.getAttribute("action");

// 새로 그렸으면 true. 받는 사이에 고친 값이 있으면 그리지 않는다 — 다음 차례에 그 값을 실어 다시 받는다.
async function ledgerRefresh(form) {
  const sent = ledgerValues(form);
  const body = new FormData(form);
  body.set("action", "keep");
  body.delete("file"); // 고르던 값만 — 아직 안 올린 파일은 보내지 않는다
  const response = await fetch(ledgerUrl(form), { method: "POST", body });
  if (!response.ok) return false;
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  const fresh = page.querySelector("[data-ledger-map]");
  if (!fresh || ledgerValues(form) !== sent) return false;
  const focus = ledgerFocus(form);
  fresh.querySelector('input[type="file"]').replaceWith(form.querySelector('input[type="file"]')); // 골라 둔 파일
  form.replaceChildren(...fresh.childNodes);
  form.ledgerBase = ledgerSignature(form);
  ledgerRefocus(form, focus);
  return true;
}

// 읽기의 끝(읽음·실패)이나 도우미 꺼짐, AI 제안의 끝을 알리면 멈춘다. 상한을 넘으면 「다시 보기」·
// 「새로고침」만 남는다.
function ledgerPoll(form) {
  if (ledgerPolling) return;
  ledgerPolling = true;
  let left = LEDGER_POLL_LIMIT;
  const next = () => setTimeout(ask, ledgerReading ? LEDGER_POLL_MS : LEDGER_AI_POLL_MS);
  const ask = async () => {
    try {
      const response = await fetch(ledgerUrl(form), { headers: { Accept: "application/json" }, cache: "no-store" });
      if (response.ok) {
        const state = await response.json();
        const text = form.querySelector("[data-reading-text]");
        if (state.pending) {
          ledgerReading = true;
          if (text.textContent !== state.status) text.textContent = state.status;
        }
        const read = ledgerReading && !state.pending;
        const found = !state.ai && form.querySelector("[data-ai-finding]") !== null;
        if ((read || found) && (await ledgerRefresh(form))) {
          if (read) ledgerReading = false;
          const live = document.querySelector("[data-say]");
          if (live && !form.querySelector("[data-read-failed]")) live.textContent = read ? "머리 줄을 읽었습니다" : "AI 제안을 다 찾았습니다";
        }
        if (!state.wait && !(ledgerReading && !state.pending) && !form.querySelector("[data-ai-finding]")) {
          ledgerPolling = ledgerReading = false;
          return;
        }
      }
    } catch {
      // 연결이 잠깐 끊겨도 다음 차례에 다시 묻는다.
    }
    if (--left > 0) next();
    else ledgerPolling = ledgerReading = false;
  };
  next();
}

document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("[data-ledger-map]");
  if (!form) return;
  ledgerReading = Boolean(form.querySelector("[data-reading-text]").textContent);
  if (ledgerReading || form.querySelector("[data-ai-finding]")) ledgerPoll(form);
});

function ledgerSource(select) {
  const badge = select.closest("li").querySelector("[data-source]");
  badge.className = "sc-badge sc-badge--success";
  badge.textContent = "관리자";
  badge.hidden = !select.value;
  select.removeAttribute("aria-invalid");
  select.removeAttribute("aria-describedby");
  ledgerExtra(select);
}

// 역할과 추가 칸 이름은 「추가 칸」을 고른 줄에만. 다른 칸으로 바꾸면 역할을 비운다.
function ledgerExtra(select) {
  const row = select.closest("li");
  const extra = select.value === "extra";
  const role = row.querySelector("[data-role]");
  role.disabled = !extra;
  if (!extra) {
    role.value = "";
    role.removeAttribute("aria-invalid");
    role.removeAttribute("aria-describedby");
  }
  row.querySelector("[data-extra-name]").hidden = !extra;
}

// 확인 전 판 번호 — 확인된 맞춤과 같게 읽으면 지금 판(역할만 바꿀 때), 칸을 바꾸면 다음 판.
function ledgerSignature(form, valueOf = (el) => el.value) {
  const parts = [];
  for (const el of form.querySelectorAll("select, input")) {
    if (el.name && el.type !== "file" && !el.name.startsWith("role_") && el.name !== "action") parts.push(el.name + "=" + valueOf(el));
  }
  return parts.join("&");
}

function ledgerVersion(form) {
  const shown = form.querySelector("[data-version][data-same]");
  if (!shown) return;
  form.ledgerBase ??= ledgerSignature(form);
  const now = Number(shown.dataset.this);
  shown.textContent = ledgerSignature(form) === form.ledgerBase ? now : now + 1;
}

function ledgerKind(select) {
  const sheet = select.closest("[data-sheet]");
  const fields = JSON.parse(document.getElementById("lm-model").textContent)[select.value] || [];
  for (const field of sheet.querySelectorAll("[data-field]")) {
    field.replaceChildren(new Option("맞추지 않음", ""), ...fields.map(([name, label]) => new Option(label, name)));
    ledgerSource(field);
  }
  for (const cell of sheet.querySelectorAll("[data-role-cell]")) cell.hidden = select.value !== "customers";
  sheet.querySelector("[data-rows]").hidden = !select.value;
  sheet.querySelector("[data-row]").disabled = !select.value;
  sheet.querySelector("[data-id]").disabled = !select.value;
}

// 머리 줄 번호를 바꾼 시트를 한 번에 다시 읽게 한다 — 요청은 폼 전체를 싣는다.
const rowMoved = (el) => Boolean(el.value) && el.value !== el.dataset.row;
async function ledgerReread(form, sheets) {
  const body = new FormData(form);
  body.set("action", "reread");
  const response = await fetch(ledgerUrl(form), { method: "POST", body, headers: { Accept: "application/json" } });
  if (!response.ok) return;
  const result = await response.json();
  form.querySelector("[data-reading-text]").textContent = result.errors.join(" ") || result.status;
  form.querySelector("[data-reading-again]").hidden = Boolean(result.errors.length);
  if (result.errors.length) return;
  for (const sheet of sheets) sheet.querySelector("[data-read-at]").textContent = "다시 읽는 중";
  ledgerReading = true;
  ledgerPoll(form);
}

// 판 번호의 바탕은 서버가 그린 값이다 — 이 파일이 뜨기 전에 고른 값이 바탕이 되지 않게 한다.
document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("form[data-ledger-map]");
  if (!form) return;
  form.ledgerBase = ledgerSignature(form, drawnValue);
  for (const select of form.querySelectorAll("[data-kind]")) if (changed(select)) ledgerKind(select);
  for (const select of form.querySelectorAll("[data-field]")) if (changed(select)) ledgerSource(select);
  ledgerVersion(form);
  // 뜨기 전에 바꾼 머리 줄 번호(이슈 484). 아직 치는 중인 칸은 곧 올 change 에 맡긴다.
  const moved = [...form.querySelectorAll("[data-row]")].filter((el) => window.axEarly?.committed.has(el) && rowMoved(el));
  if (moved.length) ledgerReread(form, moved.map((el) => el.closest("[data-sheet]")));
});

document.addEventListener("change", (event) => {
  const input = event.target;
  const form = input.form;
  if (!form || !form.hasAttribute("data-ledger-map")) return;
  queueMicrotask(() => ledgerVersion(form));
  const sheet = input.closest("[data-sheet]");
  if (input.hasAttribute("data-kind")) {
    ledgerKind(input);
  } else if (input.hasAttribute("data-field")) {
    ledgerSource(input);
  } else if (input.hasAttribute("data-role")) {
    input.removeAttribute("aria-invalid");
    input.removeAttribute("aria-describedby");
  } else if (input.hasAttribute("data-row") && rowMoved(input)) {
    ledgerReread(form, [sheet]);
  }
});

// 회사 전환·계정 팝업(details.ax-pop): 하나만 열고, Esc·바깥 누름·고른 뒤 닫는다. Esc 로 닫으면 단추로 초점이 돌아온다.
document.addEventListener("toggle", (event) => {
  const pop = event.target;
  if (!(pop instanceof HTMLDetailsElement) || !pop.classList.contains("ax-pop") || !pop.open) return;
  for (const other of document.querySelectorAll("details.ax-pop[open]")) if (other !== pop) other.open = false;
}, true);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const pop = document.querySelector("details.ax-pop[open]");
  if (!pop) return;
  pop.open = false;
  pop.querySelector("summary")?.focus();
});
document.addEventListener("click", (event) => {
  for (const pop of document.querySelectorAll("details.ax-pop[open]")) {
    if (!(event.target instanceof Node) || !pop.contains(event.target)) pop.open = false;
  }
});

// 서랍 바깥(어두운 면)을 누르면 닫힌다. 서랍 안쪽 빈 여백도 대상이 서랍 자신이라 좌표로 가른다.
document.addEventListener("click", (event) => {
  const drawer = event.target;
  if (!(drawer instanceof HTMLDialogElement) || !drawer.classList.contains("ax-drawer")) return;
  const box = drawer.getBoundingClientRect();
  const inside =
    event.clientX >= box.left && event.clientX <= box.right && event.clientY >= box.top && event.clientY <= box.bottom;
  if (!inside) drawer.close();
});

// 오류 화면의 「이전 화면」: 돌아갈 곳이 있을 때만 보인다.
for (const back of document.querySelectorAll("[data-back]")) {
  if (history.length < 2) continue;
  back.hidden = false;
  back.addEventListener("click", () => history.back());
}

// 보낸 폼은 잠깐 잠근다 — 두 번 누른 둘째는 보내지 않는다. `requestSubmit()` 은 누른 단추가 없다.
// 요청을 멈춰도 화면에는 사건이 없어 시간으로 푼다(이슈 399). 그 뒤 다시 보낸 것은 서버가 받는다(이슈 395).
const SENT_LOCK_MS = 3000;
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !event.submitter || form.method !== "post") return;
  const now = performance.now();
  if (now - form.dataset.sent < SENT_LOCK_MS) event.preventDefault(); // 보낸 적 없으면 NaN 이라 보낸다
  else form.dataset.sent = now;
});
// 뒤로 가기로 되살아난 화면은 다시 보낼 수 있다.
window.addEventListener("pageshow", () => {
  for (const form of document.querySelectorAll("form[data-sent]")) delete form.dataset.sent;
});

// 거래처를 고르면 화면의 값을 남기고 그 거래처로 품목을 다시 읽는다. 사람이 바꾼 때만.
// 글쇠로 옮겨 다니는 중에는 Enter 나 칸을 벗어날 때까지 기다린다 — 지나친 거래처마다 읽으면 과금된다.
(() => {
  const isPick = (el) => el.name === "customer" || el.name === "customer_other";
  const formOf = (event) => (isPick(event.target) ? event.target.closest("form[data-reread]") : null);
  let arrowing = false;
  const differs = (form) =>
    (form.elements.customer_other?.value || form.elements.customer?.value || "") !==
    form.elements["draft-customer"].value;
  const send = (form) => {
    arrowing = false;
    if (differs(form)) form.requestSubmit(form.querySelector('[value="reread"]'));
  };
  document.addEventListener("pointerdown", (event) => {
    if (isPick(event.target.closest("label")?.control ?? event.target)) arrowing = false; // 라벨도
  });
  document.addEventListener("keydown", (event) => {
    const form = formOf(event);
    if (!form) return;
    if (event.key !== "Enter") arrowing = true;
    else if (differs(form)) {
      event.preventDefault();
      send(form);
    }
  });
  document.addEventListener("change", (event) => {
    const form = formOf(event);
    if (form && event.isTrusted && !arrowing) send(form);
  });
  document.addEventListener("focusout", (event) => {
    const form = formOf(event);
    if (form && arrowing && event.relatedTarget?.name !== event.target.name) send(form);
  });
  // 뜨기 전에 사람이 고른 거래처(이슈 484). window 의 DOMContentLoaded 는 되살리기(아래)보다 뒤라
  // 고치던 값이 함께 실린다. 글쇠로 고르는 중이면 지금처럼 Enter 나 칸을 벗어날 때 보낸다.
  addEventListener("DOMContentLoaded", () => {
    const picks = document.querySelectorAll('form[data-reread] :is([name="customer"], [name="customer_other"])');
    const picked = [...picks].find((el) => window.axEarly?.committed.has(el));
    if (!picked) return;
    const at = document.activeElement;
    if (at && isPick(at) && at.name === window.axEarly.key) arrowing = true;
    else send(picked.form);
  });
})();

// 확인할 건에서 고치던 값(이슈 422): 다른 건·메뉴에 다녀와도 남게 이 탭의 저장소에 둔다. 주문 글에는 이름·전화번호가
// 있어 로그인·회사가 바뀌거나, 로그아웃하거나, 건이 끝나면 버린다. 저장한 값이 아니라서 되살리면 알린다.
(() => {
  const KEEP = "ax-keep:";
  const login = document.querySelector("script[data-mark]")?.dataset;
  const tenant = login?.tenant;
  const box = document.querySelector("[data-keep]");
  const key = box && login && `${KEEP}${login.mark}:${tenant}:${box.dataset.keep}`;
  const queue = document.querySelector("[data-queue]");
  let gone = false; // 보냈거나 로그아웃했다 — 다시 고치기 전엔 남기지 않는다

  const store = (run) => {
    try {
      return run(sessionStorage);
    } catch {
      return null; // 저장소를 못 쓰는 브라우저는 남기지 않는다
    }
  };
  const purge = (keeps) =>
    store((s) => {
      for (const name of Object.keys(s)) if (name.startsWith(KEEP) && !keeps(name, s)) s.removeItem(name);
    });
  const forget = () => {
    gone = true;
    purge(() => false);
  };

  // 로그인 표시가 없는 화면이라도 표시 쿠키가 남아 있으면(문맥 없이 그리는 500) 버리지 않는다.
  if (login) {
    const open = queue?.dataset.open.split(" ");
    purge((name, s) => {
      if (!name.startsWith(`${KEEP}${login.mark}:`)) return false;
      if (!tenant) return true;
      const mine = `${KEEP}${login.mark}:${tenant}:`;
      if (!name.startsWith(mine)) return false;
      // 확인·버림으로 이 흐름의 목록에서 빠진 건
      return !open || JSON.parse(s.getItem(name)).flow !== queue.dataset.queue || open.includes(name.slice(mine.length));
    });
  } else if (!document.cookie.split("; ").some((c) => c.startsWith("ax_login_mark="))) {
    purge(() => false);
  }
  addEventListener("ax-login", forget);
  document.addEventListener("submit", (event) => {
    if (event.target.hasAttribute("data-logout")) forget();
  });
  if (!key) return;

  const forms = () => ({ card: box.querySelector("form.ax-draft"), customer: box.querySelector("form.ax-cust") });
  const controls = (form) =>
    [...(form?.elements ?? [])].filter(
      (el) => el.name && el.matches("input:not([type=hidden]), select, textarea"),
    );
  const checkable = (el) => el.type === "checkbox" || el.type === "radio";
  const value = (el) => (checkable(el) ? el.checked : el.value);

  // 품목 줄 칸은 초안 줄 번호(`at-*`)에 묶는다.
  const LINE = /^(code|qty|unit|drop|dup)-(\d+)$/;
  const field = (form, el) => {
    const [, name, i] = el.name.match(LINE) ?? [];
    return name ? { name, line: Number(form.elements[`at-${i}`]?.value ?? i) } : { name: el.name };
  };
  const lineCount = () => Number(forms().card?.elements.lines?.value ?? 0);

  const save = () => {
    const items = [];
    for (const [form, element] of Object.entries(forms())) {
      const all = controls(element);
      const touched = new Set(all.filter(changed).map((el) => el.name));
      for (const el of all) {
        if (!("unsaved" in box.dataset) && !touched.has(el.name)) continue;
        items.push({ form, ...field(element, el), of: checkable(el) ? el.value : "", value: value(el) });
      }
    }
    const { seen, customer } = box.dataset;
    store((s) =>
      items.length
        ? s.setItem(key, JSON.stringify({ flow: queue?.dataset.queue, seen, customer, lines: lineCount(), items }))
        : s.removeItem(key),
    );
  };
  const note = (which) => (box.querySelector(`[data-keep-note="${which}"]`).hidden = false);

  const control = (form, name, of) =>
    controls(forms()[form]).find((c) => c.name === name && (!checkable(c) || c.value === of));
  const holds = (el, code) => el && (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === code));

  // 카드의 거래처 칸은 그 사이 꼴이 바뀔 수 있다(목록 → 후보 라디오 → 제안 패널). 고른 코드를 지금 있는 칸에 넣는다.
  // 패널에는 고르기만 하고 「같음」은 누르지 않는다. 넣을 칸이 없으면 null 이다.
  const customerFields = (code) => {
    const list = control("card", "customer", "");
    if (list?.tagName === "SELECT") return holds(list, code) ? [[list, code]] : null;
    const radios = controls(forms().card).filter((c) => c.name === "customer");
    const other = control("card", "customer_other", "");
    if (!code) return radios.some((c) => c.checked) ? null : [];
    const radio = radios.find((c) => c.value === code);
    if (radio) return [[radio, true], ...(other ? [[other, ""]] : [])];
    if (holds(other, code)) return [...radios.map((c) => [c, false]), [other, code]];
    const candidate = control("customer", "candidate", code);
    if (candidate) return [[candidate, true]];
    const panel = control("customer", "other", "");
    return holds(panel, code) ? [[panel, code]] : null;
  };

  // 뜨기 전에 손댄 칸은 input·change 가 이미 지나갔다 — 되살릴 것이 없어도 지금 남긴다(이슈 489).
  const saveEarly = () => {
    if (Object.values(forms()).flatMap(controls).some((el) => window.axEarly?.touched.has(el))) save();
  };

  const restore = () => {
    const kept = JSON.parse(store((s) => s.getItem(key)) ?? "null");
    if (!kept) return saveEarly();
    if (kept.seen !== box.dataset.seen) {
      store((s) => s.removeItem(key));
      note("lost");
      return saveEarly();
    }
    // 그 사이 거래처를 맞췄으면 거래처 고르기만 버린다 — 나머지는 저장 막기(판)가 그대로 본다.
    const matched = kept.customer !== box.dataset.customer;
    const wanted = []; // [칸, 남긴 값]
    const picks = []; // 카드의 거래처 칸
    let lost = false;
    for (const item of kept.items) {
      if (matched && (item.form === "customer" || item.name.startsWith("customer"))) {
        lost = true;
      } else if (item.form === "card" && ["customer", "customer_other"].includes(item.name)) {
        picks.push(item);
      } else if (item.line !== undefined && kept.lines !== lineCount()) {
        lost = true; // 초안 줄을 확실히 맞출 수 없다
      } else {
        const name = item.line === undefined ? item.name : `${item.name}-${item.line}`;
        const el = control(item.form, name, item.of);
        if (el) wanted.push([el, item.value]);
        else if (item.value) lost = true;
      }
    }
    // 뜨기 전에 거래처를 골랐으면 그것이 남겨 둔 것보다 나중이다(이슈 484)
    const early = controls(forms().card).some((el) => el.name.startsWith("customer") && window.axEarly?.committed.has(el));
    if (picks.length && !early) {
      // 「다른 거래처」가 후보 고르기보다 먼저다(서버와 같다).
      const chosen =
        picks.find((p) => p.name === "customer_other" && p.value) ?? picks.find((p) => p.of && p.value);
      const fields = customerFields(chosen ? chosen.of || chosen.value : (picks.find((p) => !p.of)?.value ?? ""));
      if (fields) wanted.push(...fields);
      else lost = true;
    }
    // 뜨기 전에 손댄 칸은 남겨 둔 값보다 나중이다(이슈 486). 글·체크 칸은 건드리지 않는다. 고른 칸은 남긴 값을
    // 거쳐 지금 값으로 돌아온다 — 그래야 남긴 품목을 따라 채운 단위가 새 품목을 따라간다.
    const mine = Object.values(forms())
      .flatMap(controls)
      .filter((el) => window.axEarly?.touched.has(el))
      .map((el) => [el, value(el)]);
    const held = (el) => mine.some(([m]) => m.form === el.form && m.name === el.name); // 라디오는 묶음째
    const found = wanted.filter(([el, was]) => value(el) !== was && (el.tagName === "SELECT" || !held(el)));
    const put = (el, was) => (el[checkable(el) ? "checked" : "value"] = was);
    const changes = (el) => el.dispatchEvent(new Event("change", { bubbles: true }));
    const set = () => {
      for (const [el, was] of found) put(el, was);
    };
    set();
    // 처리·거래처·품목에 딸린 칸을 맞춘 뒤, 그 맞춤이 덮은 값을 다시 넣는다.
    for (const [el] of found) changes(el);
    set();
    for (const [el, was] of found) if (was && el.closest("details")) el.closest("details").open = true;
    if (found.some(([el]) => !held(el))) note("kept");
    if (lost || wanted.some(([el, was]) => !held(el) && value(el) !== was)) note("lost");
    for (const [el, was] of mine) {
      if (value(el) === was) continue;
      put(el, was);
      if (el.tagName === "SELECT") changes(el);
    }
    save();
  };

  for (const type of ["input", "change"]) {
    document.addEventListener(type, (event) => {
      if (!box.contains(event.target) || !event.target.form) return;
      if (event.isTrusted) gone = false;
      if (!gone) save();
    });
  }
  // 보낸 값은 서버가 갖는다. 거절돼 다시 그린 화면은 `data-unsaved` 로 다시 남긴다.
  document.addEventListener("submit", (event) => {
    if (!box.contains(event.target)) return;
    gone = true;
    store((s) => s.removeItem(key));
  });
  document.addEventListener("DOMContentLoaded", "unsaved" in box.dataset ? save : restore);
})();

// 붙박이 단추 줄은 초안 폼 위로 못 올라간다 — 폼 머리가 화면 끝에 걸치면 품목 칸 앞·아래 탭 뒤에 박힌다.
// 머리가 줄 높이만큼 올라오기 전에는 제자리(폼 끝)에 둔다. 두 자리 모두 같은 칸을 차지해 화면은 밀리지 않는다(이슈 432).
(() => {
  const bar = document.querySelector(".ax-detail form.ax-draft > .ax-actions");
  if (!bar) return;
  const place = () => {
    const tabs = document.querySelector(".ax-tabs");
    const floor = tabs?.offsetHeight ? tabs.getBoundingClientRect().top : innerHeight;
    bar.classList.toggle("ax-actions--flow", bar.parentElement.getBoundingClientRect().top + bar.offsetHeight > floor);
  };
  addEventListener("scroll", place, { capture: true, passive: true });
  addEventListener("resize", place);
  new ResizeObserver(place).observe(document.body);
  place();
})();

// 물음의 보기 단추(data-fill): 그 칸에 값을 넣는다. 품목이면 위의 change 처리가 단가·단위를 맞춘다.
const fillField = (id, value) => {
  const field = document.getElementById(id);
  if (!field || value === undefined) return;
  field.value = value;
  field.dispatchEvent(new Event("input", { bubbles: true }));
  field.dispatchEvent(new Event("change", { bubbles: true }));
};
document.addEventListener("click", (event) => {
  const button = event.target instanceof Element && event.target.closest("[data-fill]");
  if (!button) return;
  fillField(button.dataset.fill, button.dataset.value);
  if (button.dataset.valueAlso) fillField(button.dataset.fillAlso, button.dataset.valueAlso);
});

// 품목 찾기(data-find): 품목 칸의 「전체」 목록에서 이름·규격·코드로 추려 단추로 낸다. 띄어쓰기는 접는다.
const FOUND_LIMIT = 8;
const foldWord = (text) => text.replace(/\s+/g, "").toLowerCase();
const showFound = (input) => {
  const select = document.getElementById(input.dataset.find);
  const list = input.nextElementSibling;
  const say = list.nextElementSibling;
  const word = foldWord(input.value);
  const found = word
    ? [...select.querySelectorAll('optgroup[label="전체"] option')].filter((o) => foldWord(o.textContent).includes(word))
    : [];
  list.replaceChildren(
    ...found.slice(0, FOUND_LIMIT).map((option) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "sc-btn sc-btn--secondary sc-btn--sm";
      button.textContent = option.textContent;
      button.addEventListener("click", () => {
        fillField(select.id, option.value);
        input.value = "";
        showFound(input);
        select.focus();
      });
      const item = document.createElement("li");
      item.append(button);
      return item;
    }),
  );
  list.hidden = !found.length;
  say.textContent = !word ? "" : found.length ? `${found.length}개` : "맞는 품목 없음";
};
document.addEventListener("input", (event) => {
  if (event.target.matches?.("[data-find]")) showFound(event.target);
});
// 찾기 칸의 Enter 는 확인이 아니라 첫 결과를 고른다
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !event.target.matches?.("[data-find]")) return;
  event.preventDefault();
  event.stopPropagation();
  event.target.nextElementSibling.querySelector("button")?.click();
}, true);
