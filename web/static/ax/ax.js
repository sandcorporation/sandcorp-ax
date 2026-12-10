// 화면 안 확인 상자: Esc 는 「그만두기」와 같다.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const cancel = document.querySelector("[data-esc]");
  if (cancel) {
    event.preventDefault();
    cancel.click();
  }
});

// 처리 결과 알림: 쪽을 다 그린 뒤 live 영역에 넣어야 화면 낭독기가 읽는다.
document.addEventListener("DOMContentLoaded", () => {
  const live = document.querySelector("[data-say]");
  if (live && live.dataset.say) {
    requestAnimationFrame(() => {
      live.textContent = live.dataset.say;
    });
  }
});

// 처리를 바꾸면 그 처리에만 쓰는 칸(data-kinds)을 바로 보이거나 숨긴다.
document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || select.name !== "kind" || !select.form) return;
  for (const box of select.form.querySelectorAll("[data-kinds]")) {
    box.hidden = box.disabled = !box.dataset.kinds.split(" ").includes(select.value);
  }
});
