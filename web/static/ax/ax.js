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
