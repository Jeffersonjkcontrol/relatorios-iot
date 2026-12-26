// Codigo compartilhado entre todas as paginas
// API publica: window.app.{currentPlatform, jget, setDatalist, debounced, fmtQtd, fmtTotais, temKg, concluirOp}

(function () {
  const STORAGE_THEME = 'theme';
  // Mensagens em pt-BR

  /* ---------- Plataforma ---------- */
  // Uma só: o jkcontrol.online ou a instalação local dele (o endereço fica no servidor, no .env).
  const currentPlatform = () => 'jkcontrol';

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

  /* Concluir a OP pela tela (Fábrica → Ordens e PCP): pergunta antes e devolve true se concluiu.
     maquinas: onde ela roda agora; falta: o que ainda não foi feito, já com a unidade. */
  async function concluirOp({id, numero, maquinas, falta, conjunto}) {
    const texto = [`Concluir a OP ${numero}?`];
    if (falta) texto.push(`Ela ainda não fez a quantidade planejada: resta fazer ${falta}.`);
    if (conjunto) texto.push('É uma OP de conjunto: todas as peças dela terminam juntas.');
    if (maquinas) texto.push(`Ela está em produção em: ${maquinas}${maquinas.includes(', ') ? ', e termina em todas' : ''}.`,
      'Se a máquina continuar rodando com o cartão desta OP, o próximo ciclo reabre a OP. Nesse caso, passe antes o cartão da próxima.');
    if (!confirm(texto.join('\n\n'))) return false;
    const r = await fetch(`/api/mes/ordens/${id}/concluir`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || r.statusText);
    return true;
  }

  function debounced(fn, ms = 400) {
    let t;
    return function (...args) {
      clearTimeout(t);
      t = setTimeout(() => fn.apply(this, args), ms);
    };
  }

  window.app = {
    currentPlatform,
    currentTheme,
    setTheme,
    jget,
    setDatalist,
    debounced,
    fmtQtd,
    fmtTotais,
    temKg,
    concluirOp,
  };

  document.addEventListener('DOMContentLoaded', () => {
    updateThemeIcon();
    ajustarTopbar();
    revealActiveNav();
    window.addEventListener('resize', agendarAjusteTopbar);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(agendarAjusteTopbar);  // a fonte Inter muda a largura
    const btn = document.getElementById('theme-toggle');
    if (btn) btn.addEventListener('click', toggleTheme);
  });
})();
