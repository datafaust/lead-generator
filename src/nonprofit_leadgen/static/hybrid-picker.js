(() => {
  const form = document.getElementById('prospect-picker');
  if (!form) return;
  const input = document.getElementById('prospect-search');
  const selected = document.getElementById('prospect-id');
  const results = document.getElementById('prospect-results');
  const status = document.getElementById('prospect-status');
  const inspect = document.getElementById('inspect-prospect');
  const paidForm = document.getElementById('paid-research');
  let paidStale = false;

  function invalidatePaid() {
    paidStale = true;
    if (!paidForm) return;
    Array.from(paidForm.elements).forEach(control => {
      if (control.type === 'checkbox') control.checked = false;
      control.disabled = true;
    });
  }

  paidForm?.addEventListener('submit', event => {
    if (paidStale) event.preventDefault();
  });

  let timer, controller, revision = 0, matches = [], active = -1;

  function close() {
    results.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    active = -1;
  }

  function cancel() {
    clearTimeout(timer);
    controller?.abort();
    revision += 1;
    close();
  }

  function choose(index) {
    const match = matches[index];
    if (!match) return;
    invalidatePaid();
    cancel();
    input.value = `${match.name} (#${match.organization_id})`;
    selected.value = match.organization_id;
    inspect.disabled = false;
    status.textContent = 'Loading selected prospect…';
    form.requestSubmit();
  }

  function highlight(index) {
    active = index;
    Array.from(results.children).forEach((option, i) => {
      option.setAttribute('aria-selected', String(i === active));
    });
    input.setAttribute('aria-activedescendant', results.children[active].id);
    results.children[active].scrollIntoView({block: 'nearest'});
  }

  input.addEventListener('input', () => {
    invalidatePaid();
    cancel();
    selected.value = '';
    inspect.disabled = true;
    results.replaceChildren();
    matches = [];
    const query = input.value.trim();
    if (!query) {
      status.textContent = 'Type a prospect name to search this campaign.';
      return;
    }
    status.textContent = 'Searching…';
    const current = revision;
    timer = setTimeout(async () => {
      controller = new AbortController();
      const url = new URL(form.dataset.lookupUrl, window.location.origin);
      url.searchParams.set('campaign', form.elements.campaign.value);
      url.searchParams.set('q', query);
      try {
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok) throw new Error('Lookup failed');
        const data = await response.json();
        if (current !== revision) return;
        matches = data.prospects;
        results.replaceChildren();
        matches.forEach((match, index) => {
          const option = document.createElement('li');
          option.id = `prospect-option-${index}`;
          option.setAttribute('role', 'option');
          option.setAttribute('aria-selected', 'false');
          option.textContent = `${match.name} (#${match.organization_id})`;
          option.addEventListener('mousedown', event => event.preventDefault());
          option.addEventListener('click', () => { choose(index); input.focus(); });
          results.append(option);
        });
        results.hidden = !matches.length;
        input.setAttribute('aria-expanded', String(!!matches.length));
        status.textContent = matches.length
          ? `${matches.length} matches (up to 20). Use arrow keys and Enter to load a prospect.`
          : 'No matching prospects in this campaign.';
      } catch (error) {
        if (current !== revision || error.name === 'AbortError') return;
        status.textContent = 'Prospect lookup failed. Edit the search to try again.';
      }
    }, 200);
  });

  input.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      cancel();
      status.textContent = selected.value ? 'Prospect selected.' : 'Search dismissed. Edit the name to search again.';
    } else if (!results.hidden && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      const down = event.key === 'ArrowDown';
      const next = active < 0 ? (down ? 0 : matches.length - 1) : active + (down ? 1 : -1);
      highlight((next + matches.length) % matches.length);
    } else if (event.key === 'Enter' && !results.hidden && active >= 0) {
      event.preventDefault();
      choose(active);
    }
  });
  input.addEventListener('blur', cancel);
  form.addEventListener('submit', event => {
    invalidatePaid();
    if (!selected.value) {
      event.preventDefault();
      status.textContent = 'Select a matching prospect before inspecting.';
    }
  });
  const campaign = document.querySelector('select[name="campaign"]');
  campaign.form.addEventListener('submit', invalidatePaid);
  campaign.addEventListener('change', () => {
    invalidatePaid();
    cancel();
    selected.value = '';
    input.value = '';
    inspect.disabled = true;
    campaign.form.requestSubmit();
  });
})();
