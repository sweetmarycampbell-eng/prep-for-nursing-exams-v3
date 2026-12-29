(() => {
  const form = document.querySelector("[data-leitner-review-form]");
  if (!form) return;
  const type = form.dataset.questionType;
  const answerField = form.querySelector('[name="answer_json"]');
  const orderList = form.querySelector("[data-order-list]");
  const hotspot = form.querySelector("[data-hotspot-stage]");
  let point = null;
  if (orderList) {
    orderList.addEventListener("click", (event) => {
      const button = event.target.closest("[data-order-up], [data-order-down]");
      if (!button) return;
      const item = button.closest("li");
      if (button.hasAttribute("data-order-up") && item.previousElementSibling) {
        orderList.insertBefore(item, item.previousElementSibling);
      }
      if (button.hasAttribute("data-order-down") && item.nextElementSibling) {
        orderList.insertBefore(item.nextElementSibling, item);
      }
    });
  }
  if (hotspot) {
    hotspot.addEventListener("click", (event) => {
      const rect = hotspot.getBoundingClientRect();
      point = {
        x: Math.round(((event.clientX - rect.left) / rect.width) * 1000) / 10,
        y: Math.round(((event.clientY - rect.top) / rect.height) * 1000) / 10,
      };
      const pin = hotspot.querySelector("[data-hotspot-pin]");
      pin.style.left = `${point.x}%`;
      pin.style.top = `${point.y}%`;
      pin.hidden = false;
    });
  }
  form.addEventListener("submit", (event) => {
    if (type === "ordered") {
      answerField.value = JSON.stringify(Array.from(orderList.querySelectorAll("li"), (item) => item.dataset.orderKey));
    } else if (type === "hotspot") {
      if (!point) {
        event.preventDefault();
        return;
      }
      answerField.value = JSON.stringify(point);
    }
  });
})();
