// Статическая демонстрация: решение показывается на странице, но никуда не отправляется.
document.querySelectorAll('form[data-demo]').forEach((form) => {
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const approved = event.submitter && event.submitter.value === 'approve';
    const card = form.closest('li');
    const pill = card.querySelector('.meta .pill');
    card.className = approved ? 'approved' : 'rejected';
    pill.className = 'pill ' + card.className;
    pill.textContent = approved ? 'Утверждено' : 'Отклонено';
    const text = document.createElement('pre');
    text.textContent = form.elements.body.value;
    const note = document.createElement('p');
    note.className = 'hint';
    note.textContent = 'Это показ: решение не сохраняется. В рабочей версии оно попадает в журнал.';
    form.replaceWith(text, note);
  });
});
