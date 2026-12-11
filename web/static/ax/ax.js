// 화면 안 확인 상자: Esc 는 「그만두기」와 같다.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const cancel = document.querySelector("[data-esc]");
  if (cancel) {
    event.preventDefault();
    cancel.click();
  }
});

// 동작 뒤 초점 — 모든 화면이 같은 법: 화면이 정한 자리(data-focus — 누른 단추·다음 초안·
// 그 칸 제목·오류 칸)로 옮긴다. 결과 알림(data-toast)이 있으면 그 자리의 설명으로 붙여 초점과 함께
// 읽히게 하고, 정한 자리가 없거나 초점을 못 받으면 알림 자체로 옮긴다.
document.addEventListener("DOMContentLoaded", () => {
  const spot = document.querySelector("[data-focus]");
  const toast = document.querySelector("[data-toast]");
  const told = spot && spot.getAttribute("aria-describedby");
  if (spot && toast) spot.setAttribute("aria-describedby", [toast.getAttribute("aria-labelledby"), told].filter(Boolean).join(" "));
  if (spot) spot.focus();
  if (!toast || (spot && document.activeElement === spot)) return;
  if (spot) {
    if (told) spot.setAttribute("aria-describedby", told);
    else spot.removeAttribute("aria-describedby");
  }
  toast.focus();
});

// 처리를 바꾸면 그 처리에만 쓰는 칸(data-kinds)을 바로 보이거나 숨긴다.
document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || select.name !== "kind" || !select.form) return;
  for (const box of select.form.querySelectorAll("[data-kinds]")) {
    box.hidden = box.disabled = !box.dataset.kinds.split(" ").includes(select.value);
  }
  const ok = select.form.querySelector("[data-ok-labels]");
  if (ok) ok.querySelector("[data-ok-text]").textContent = JSON.parse(ok.dataset.okLabels)[select.value] || "확인";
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

// 거래처를 고르면 「기존 주문」 후보를 그 거래처의 것으로 바로 바꾼다(고르기 전엔 거래처 후보들).
document.addEventListener("change", (event) => {
  const input = event.target;
  const form = input.form;
  if (!form || !["customer", "customer_other"].includes(input.name)) return;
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
        return;
      }
    } catch {
      // 연결이 잠깐 끊겨도 다음 차례에 다시 묻는다.
    }
    setTimeout(poll, 3000);
  };
  setTimeout(poll, 3000);
});

// 좁은 화면 메뉴(data-open): 이름·남은 수가 보이는 서랍을 연다.
document.addEventListener("click", (event) => {
  const opener = event.target instanceof Element && event.target.closest("[data-open]");
  if (!opener) return;
  const drawer = document.getElementById(opener.dataset.open);
  if (drawer instanceof HTMLDialogElement) drawer.showModal();
});

// 복사 단추(data-copy): 값을 클립보드에 넣고 화면 낭독기에 「복사했습니다」.
document.addEventListener("click", async (event) => {
  const button = event.target instanceof Element && event.target.closest("[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
  } catch {
    // 클립보드를 못 써도 값은 화면에 있다.
  }
  const live = document.querySelector("[data-say]");
  if (live) {
    live.textContent = "";
    requestAnimationFrame(() => {
      live.textContent = "복사했습니다";
    });
  }
  button.textContent = "복사함";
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
document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || select.name !== "mailbox" || !select.form) return;
  const box = select.form.querySelector(".mb-inlet");
  const scope = document.getElementById(select.getAttribute("aria-describedby"));
  const data = box && JSON.parse(box.querySelector('script[type="application/json"]').textContent);
  const view = data && data[select.value];
  if (scope && scope.classList.contains("sc-field-hint") && data) scope.textContent = view ? view.scope : "";
  if (!view) return;
  const route = select.form.querySelector('input[name="mail_route"][value="mailbox"]');
  const why = route && route.closest("label").querySelector("[data-inlet-block]");
  if (route && !route.checked) {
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
});
