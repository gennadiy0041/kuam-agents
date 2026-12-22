// Листание презентации: кнопки и клавиши. Без скрипта страница остаётся обычной и прокручивается.
const slides = [...document.querySelectorAll('.slide')];
const buttons = [...document.querySelectorAll('.pager button')];
const position = document.getElementById('pos');
let current = 0;
let goal = null;                 // куда уже едет страница: быстрые нажатия не теряются

function show(index) {
  current = index;
  position.textContent = `${index + 1} из ${slides.length}`;
  buttons[0].disabled = index === 0;
  buttons[1].disabled = index === slides.length - 1;
}

function nearest() {
  const line = window.innerHeight / 3;
  const index = slides.findIndex((slide) => slide.getBoundingClientRect().bottom > line);
  return index < 0 ? slides.length - 1 : index;
}

function go(step) {
  goal = Math.min(slides.length - 1, Math.max(0, (goal ?? nearest()) + step));
  slides[goal].scrollIntoView();
}

buttons.forEach((button) => button.addEventListener('click', () => go(Number(button.dataset.step))));
document.addEventListener('keydown', (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const step = { ArrowRight: 1, PageDown: 1, ArrowLeft: -1, PageUp: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  go(step);
});
document.addEventListener('scroll', () => {
  const index = nearest();
  if (index !== current) show(index);
}, { passive: true });
document.addEventListener('scrollend', () => { goal = null; });
window.addEventListener('wheel', () => { goal = null; }, { passive: true });
show(nearest());
// Ссылка на слайд открывает его сразу: плавная прокрутка в фоновой вкладке может не начаться.
window.addEventListener('load', () => {
  document.getElementById(location.hash.slice(1))?.scrollIntoView({ behavior: 'instant' });
});
