// Codigo compartilhado entre todas as paginas
// API publica: window.app.{currentPlatform, setPlatform, jget, setDatalist, debounced, fmtQtd, fmtTotais, temKg}

(function () {
  const STORAGE_PLATFORM = 'relatorios_ubidots_platform';
  const STORAGE_THEME = 'theme';
  const PLATFORM_LABELS = {
    jkcontrol: 'JKControl',
    ubidots: 'Ubidots Industrial',
  };
  // Mensagens em pt-BR

  /* ---------- Platform ---------- */
  function currentPlatform() {
    return localStorage.getItem(STORAGE_PLATFORM) || 'ubidots';
  }

  function setPlatform(id) {
    localStorage.setItem(STORAGE_PLATFORM, id);
    updateActiveBadge();
  }

  async function updateActiveBadge() {
    const el = document.getElementById('active-platform');
    if (!el) return;
    const id = currentPlatform();
    // Mostra fallback imediato (do cache local) enquanto busca o display
    const cached = localStorage.getItem(`platform_display_${id}`);
    // No celular o texto da pílula fica oculto (só a bolinha): o nome vai também no title/aria-label.
    const pill = document.getElementById('active-platform-pill');
    const mostrar = (nome) => {
      el.textContent = nome;
      if (pill) { pill.title = `Plataforma ativa: ${nome}`; pill.setAttribute('aria-label', pill.title); }
    };
    mostrar(cached || PLATFORM_LABELS[id] || id);
    try {
      const r = await fetch(`/api/platform-display?platform=${encodeURIComponent(id)}`);
      if (r.ok) {
        const d = await r.json();
        if (d.display) {
          mostrar(d.display);
          localStorage.setItem(`platform_display_${id}`, d.display);
        }
      }
    } catch {}
  }

  /* ---------- Menu do topo ---------- */
  // Em tela estreita o menu rola na horizontal; traz a aba atual para a área visível.
  function revealActiveNav() {
    const nav = document.querySelector('.topbar-nav');
    const ativo = nav && nav.querySelector('.nav-link.active');
    if (!ativo || nav.scrollWidth <= nav.clientWidth) return;
    nav.scrollLeft = ativo.offsetLeft - nav.offsetLeft - (nav.clientWidth - ativo.offsetWidth) / 2;
  }

  // No computador, se o menu não cabe numa linha, o topo vira duas linhas (CSS .duas-linhas):
  // Sair e Alternar tema nunca saem da tela. --topbar-h guarda a altura para quem calcula com ela.
  function ajustarTopbar() {
    const bar = document.querySelector('.topbar');
    const nav = bar && bar.querySelector('.topbar-nav');
    if (!nav) return;
    bar.classList.remove('duas-linhas');
    if (!window.matchMedia('(max-width: 768px)').matches && nav.scrollWidth > nav.clientWidth + 1) {
      bar.classList.add('duas-linhas');
    }
    document.documentElement.style.setProperty('--topbar-h', `${bar.offsetHeight}px`);
  }
  let topbarPendente = false;
  function agendarAjusteTopbar() {
    if (topbarPendente) return;
    topbarPendente = true;
    requestAnimationFrame(() => { topbarPendente = false; ajustarTopbar(); revealActiveNav(); });
  }

  /* ---------- Theme ---------- */
  function currentTheme() {
    return localStorage.getItem(STORAGE_THEME) || 'light';
  }

  function setTheme(t) {
    localStorage.setItem(STORAGE_THEME, t);
    document.documentElement.setAttribute('data-theme', t);
    updateThemeIcon();
  }

  function toggleTheme() {
    setTheme(currentTheme() === 'dark' ? 'light' : 'dark');
  }

  function updateThemeIcon() {
    const btn = document.getElementById('theme-toggle');
    if (!btn) return;
    const isDark = currentTheme() === 'dark';
    btn.innerHTML = isDark
      // moon
      ? `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
           <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>
         </svg>`
      // sun
      : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
           <circle cx="12" cy="12" r="4"/>
           <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/>
         </svg>`;
  }

  /* ---------- Utilities ---------- */
  async function jget(url) {
    const r = await fetch(url);
    if (!r.ok) {
      let msg = r.statusText;
      try { msg = (await r.json()).detail || msg; } catch {}
      throw new Error(msg);
    }
    return r.json();
  }

  function setDatalist(el, items) {
    if (!el) return;
    el.innerHTML = items.map(i =>
      `<option value="${i.value}">${i.text || ''}</option>`
    ).join('');
  }

  /* Quantidade na unidade do produto (app/mes/unidades.py): peça inteira, kg com até
     3 casas. Só o kg leva a sigla; peça continua só o número, como sempre foi (pç
     aparece quando há peças e kg lado a lado). Peças e kg nunca se somam: os totais
     chegam do servidor por unidade. */
  const ehKg = un => String(un || '').toUpperCase() === 'KG';
  function fmtQtd(n, un, sempreSigla = false) {
    if (n == null) return '—';
    const s = Number(n).toLocaleString('pt-BR', {maximumFractionDigits: ehKg(un) ? 3 : 0});
    return ehKg(un) ? s + ' kg' : (sempreSigla ? s + ' pç' : s);
  }
  function fmtTotais(lista) {
    const l = lista && lista.length ? lista : [{quantidade: 0, unidade: 'PC'}];
    const misto = l.some(t => ehKg(t.unidade));
    return l.map(t => fmtQtd(t.quantidade, t.unidade, misto)).join(' · ');
  }
  const temKg = lista => (lista || []).some(t => ehKg(t.unidade));

  function debounced(fn, ms = 400) {
    let t;
    return function (...args) {
      clearTimeout(t);
      t = setTimeout(() => fn.apply(this, args), ms);
    };
  }

  window.app = {
    currentPlatform,
    setPlatform,
    currentTheme,
    setTheme,
    jget,
    setDatalist,
    debounced,
    fmtQtd,
    fmtTotais,
    temKg,
    platformLabels: PLATFORM_LABELS,
  };

  document.addEventListener('DOMContentLoaded', () => {
    updateActiveBadge();
    updateThemeIcon();
    ajustarTopbar();
    revealActiveNav();
    window.addEventListener('resize', agendarAjusteTopbar);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(agendarAjusteTopbar);  // a fonte Inter muda a largura
    const btn = document.getElementById('theme-toggle');
    if (btn) btn.addEventListener('click', toggleTheme);
  });
})();
