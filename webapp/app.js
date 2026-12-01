(function () {
  'use strict';

  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg) {
    try { tg.ready(); tg.expand(); } catch (e) { /* fora do Telegram */ }
  }

  var NS = 'http://www.w3.org/2000/svg';
  var CORES = {
    alimentacao: '#f59e0b', transporte: '#3b82f6', saude: '#ef4444',
    lazer: '#a855f7', moradia: '#10b981', outros: '#94a3b8'
  };
  var COR_PADRAO = '#64748b';
  var MOEDA = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
  var LIMITE_LISTA = 30;

  var hoje = new Date();
  var estado = { mes: hoje.getMonth() + 1, ano: hoje.getFullYear(), todos: false, dados: null, req: 0 };

  function $(id) { return document.getElementById(id); }

  // Todo texto vindo do servidor entra via textContent (descrições são digitadas pelo usuário).
  function h(tag, classe, texto) {
    var e = document.createElement(tag);
    if (classe) e.className = classe;
    if (texto !== undefined) e.textContent = texto;
    return e;
  }
  function s(tag, attrs) {
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) { e.setAttribute(k, attrs[k]); }
    return e;
  }
  function limpar(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function cor(chave) { return CORES[chave] || COR_PADRAO; }

  function aviso(texto, erro) {
    var a = $('aviso');
    a.textContent = texto;
    a.className = 'aviso' + (erro ? ' erro' : '');
    a.hidden = !texto;
  }

  // ── Carregamento ─────────────────────────────────────────────────────────
  function carregar() {
    var id = ++estado.req;
    aviso('Carregando…', false);
    $('conteudo').hidden = true;
    atualizarNavegacao();

    var url = '/api/dashboard?mes=' + estado.mes + '&ano=' + estado.ano;
    fetch(url, {
      cache: 'no-store',
      headers: { 'X-Telegram-Init-Data': tg ? tg.initData : '' }
    }).then(function (r) {
      if (r.status === 401) throw new Error('auth');
      if (!r.ok) throw new Error('http');
      return r.json();
    }).then(function (dados) {
      if (id !== estado.req) return; // resposta de uma navegação antiga
      estado.dados = dados;
      aviso('', false);
      $('conteudo').hidden = false;
      desenhar(dados);
    }).catch(function (e) {
      if (id !== estado.req) return;
      aviso(e.message === 'auth'
        ? 'Acesso negado. Abra o dashboard pelo botão “📈 Dashboard” dentro do Telegram.'
        : 'Não foi possível carregar os dados. Tente novamente.', true);
    });
  }

  function atualizarNavegacao() {
    $('mes-nome').textContent = nomeMes(estado.mes, estado.ano);
    var ehAtual = estado.ano === hoje.getFullYear() && estado.mes === hoje.getMonth() + 1;
    $('next').disabled = ehAtual;
  }

  function nomeMes(m, a) {
    var nomes = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho',
      'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'];
    return nomes[m - 1] + ' de ' + a;
  }

  function mover(delta) {
    var m = estado.mes + delta, a = estado.ano;
    if (m < 1) { m = 12; a--; }
    if (m > 12) { m = 1; a++; }
    estado.mes = m; estado.ano = a; estado.todos = false;
    carregar();
  }

  // ── Desenho ──────────────────────────────────────────────────────────────
  function desenhar(d) {
    $('saldo').textContent = MOEDA.format(d.saldo);
    $('gasto').textContent = MOEDA.format(d.total_mes);
    desenharDelta(d);
    desenharCategorias(d);
    desenharDias(d);
    desenharMeses(d);
    desenharLista(d);
  }

  function desenharDelta(d) {
    var e = $('delta');
    e.className = 'delta';
    if (d.total_mes_anterior > 0) {
      var pct = (d.total_mes - d.total_mes_anterior) / d.total_mes_anterior * 100;
      var seta = pct > 0 ? '▲' : (pct < 0 ? '▼' : '=');
      e.textContent = seta + ' ' + Math.abs(pct).toFixed(0) + '% vs mês anterior';
      if (pct > 0) e.classList.add('sobe');
      if (pct < 0) e.classList.add('desce');
    } else {
      e.textContent = 'Sem gastos no mês anterior';
    }
  }

  function desenharCategorias(d) {
    var box = $('categorias');
    limpar(box);
    if (!d.categorias.length) { box.appendChild(h('p', 'vazio', 'Nenhum gasto neste mês.')); return; }

    var R = 40, C = 2 * Math.PI * R, acumulado = 0;
    var svg = s('svg', { viewBox: '0 0 100 100', role: 'img', 'aria-label': 'Gastos por categoria' });
    svg.appendChild(s('circle', { cx: 50, cy: 50, r: R, fill: 'none', stroke: 'currentColor', 'stroke-opacity': '.08', 'stroke-width': 16 }));
    d.categorias.forEach(function (c) {
      var fatia = d.total_mes > 0 ? c.total / d.total_mes * C : 0;
      svg.appendChild(s('circle', {
        cx: 50, cy: 50, r: R, fill: 'none', stroke: cor(c.chave), 'stroke-width': 16,
        'stroke-dasharray': fatia + ' ' + (C - fatia), 'stroke-dashoffset': -acumulado,
        transform: 'rotate(-90 50 50)'
      }));
      acumulado += fatia;
    });
    box.appendChild(svg);

    var ul = h('ul', 'legenda');
    d.categorias.forEach(function (c) {
      var li = h('li');
      var ponto = h('span', 'ponto'); ponto.style.background = cor(c.chave);
      li.appendChild(ponto);
      li.appendChild(h('span', 'nome', c.rotulo));
      li.appendChild(h('span', 'pct', (d.total_mes > 0 ? (c.total / d.total_mes * 100).toFixed(0) : 0) + '%'));
      li.appendChild(h('span', 'valor', MOEDA.format(c.total)));
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }

  // Gráfico de barras em SVG. itens: [{rotulo, valor, descricao, destaque}]
  function graficoBarras(box, leitura, itens, rotuloEixo) {
    limpar(box);
    var W = 320, H = 120, base = 100, topo = 8;
    var max = 0;
    itens.forEach(function (i) { if (i.valor > max) max = i.valor; });
    var svg = s('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'group', 'aria-label': rotuloEixo });
    svg.appendChild(s('line', { x1: 0, y1: base, x2: W, y2: base, stroke: 'currentColor', 'stroke-opacity': '.2' }));

    var passo = W / itens.length, larg = Math.max(2, passo * 0.68);
    itens.forEach(function (it, idx) {
      var altura = max > 0 ? (it.valor / max) * (base - topo) : 0;
      var x = idx * passo + (passo - larg) / 2;
      var barra = s('rect', {
        x: x, y: base - Math.max(altura, it.valor > 0 ? 1.5 : 0), width: larg, height: Math.max(altura, it.valor > 0 ? 1.5 : 0),
        rx: 2, 'class': 'barra', tabindex: 0, role: 'button', 'aria-label': it.descricao
      });
      barra.style.fill = it.destaque ? 'var(--destaque)' : 'var(--suave)';
      barra.style.fillOpacity = it.destaque ? '1' : '0.55';
      function mostrar() { leitura.textContent = it.descricao; }
      barra.addEventListener('click', mostrar);
      barra.addEventListener('focus', mostrar);
      svg.appendChild(barra);
      if (it.mostrarRotulo) {
        var t = s('text', { x: x + larg / 2, y: base + 12, 'text-anchor': 'middle' });
        t.textContent = it.rotulo;
        svg.appendChild(t);
      }
    });
    box.appendChild(svg);
  }

  function desenharDias(d) {
    var diasNoMes = new Date(d.ano, d.mes, 0).getDate();
    var porDia = {};
    d.dias.forEach(function (x) { porDia[x.dia] = x.total; });
    var itens = [];
    for (var dia = 1; dia <= diasNoMes; dia++) {
      var v = porDia[dia] || 0;
      itens.push({
        rotulo: String(dia), valor: v, destaque: v > 0,
        mostrarRotulo: dia === 1 || dia % 5 === 0,
        descricao: 'Dia ' + dia + ': ' + (v > 0 ? MOEDA.format(v) : 'sem gastos')
      });
    }
    $('leitura-dias').textContent = d.dias.length ? 'Toque numa barra para ver o valor.' : 'Nenhum gasto neste mês.';
    graficoBarras($('grafico-dias'), $('leitura-dias'), itens, 'Gastos por dia');
  }

  function desenharMeses(d) {
    var itens = d.historico.map(function (m, idx) {
      return {
        rotulo: m.rotulo, valor: m.total, destaque: idx === d.historico.length - 1, mostrarRotulo: true,
        descricao: nomeMes(m.mes, m.ano) + ': ' + MOEDA.format(m.total)
      };
    });
    $('leitura-meses').textContent = 'Toque numa barra para ver o valor.';
    graficoBarras($('grafico-meses'), $('leitura-meses'), itens, 'Gastos dos últimos 6 meses');
  }

  function desenharLista(d) {
    var ul = $('lista'), mais = $('mais');
    limpar(ul);
    $('qtd').textContent = d.gastos.length ? '(' + d.gastos.length + (d.gastos.length >= 500 ? '+' : '') + ')' : '';
    if (!d.gastos.length) {
      ul.appendChild(h('li', 'vazio', 'Nenhum lançamento neste mês.'));
      mais.hidden = true;
      return;
    }
    var visiveis = estado.todos ? d.gastos : d.gastos.slice(0, LIMITE_LISTA);
    visiveis.forEach(function (g) {
      var li = h('li');
      li.appendChild(h('span', 'dia', g.data.slice(8, 10) + '/' + g.data.slice(5, 7)));
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', g.rotulo));
      if (g.descricao) info.appendChild(h('span', 'desc', g.descricao));
      li.appendChild(info);
      li.appendChild(h('span', 'val', MOEDA.format(g.valor)));
      ul.appendChild(li);
    });
    if (!estado.todos && d.gastos.length > LIMITE_LISTA) {
      mais.hidden = false;
      mais.textContent = 'Ver todos (' + d.gastos.length + ')';
    } else {
      mais.hidden = true;
    }
  }

  $('prev').addEventListener('click', function () { mover(-1); });
  $('next').addEventListener('click', function () { mover(1); });
  $('mais').addEventListener('click', function () { estado.todos = true; desenharLista(estado.dados); });

  carregar();
})();
