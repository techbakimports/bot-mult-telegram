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
  var DOLAR = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'USD' });
  var LIMITE_LISTA = 30;
  var SELOS = { pendente: 'Pendente', ativo: 'Ativo', negado: 'Recusado' };

  var hoje = new Date();
  var estado = {
    mes: hoje.getMonth() + 1, ano: hoje.getFullYear(), todos: false, dados: null, req: 0,
    me: null, categorias: [], catGasto: null, catFinal: null, aba: 'resumo', resumoDesatualizado: true,
    sessao: null,        // token de sessão do PIN (só na memória da página)
    logado: false, pinDefinido: false, modoPin: 'verificar', ocultoEm: 0
  };

  function $(id) { return document.getElementById(id); }

  // Todo texto vindo do servidor entra via textContent (descrições e nomes são digitados por usuários).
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
  function moeda(v) { return MOEDA.format(v); }
  function dolar(v) { return DOLAR.format(v); }

  // ── Comunicação com o servidor ─────────────────────────────────────────────
  function api(metodo, caminho, corpo) {
    var opcoes = {
      method: metodo, cache: 'no-store',
      headers: { 'X-Telegram-Init-Data': tg ? tg.initData : '' }
    };
    if (estado.sessao) opcoes.headers['X-Sessao'] = estado.sessao;
    if (corpo !== undefined) {
      if (typeof Blob !== 'undefined' && corpo instanceof Blob) {   // foto: bytes da imagem
        opcoes.headers['Content-Type'] = corpo.type || 'image/jpeg';
        opcoes.body = corpo;
      } else {
        opcoes.headers['Content-Type'] = 'application/json';
        opcoes.body = JSON.stringify(corpo);
      }
    }
    return fetch(caminho, opcoes).then(function (r) {
      var renovada = r.headers.get('X-Sessao');   // o servidor renova a janela a cada uso
      if (renovada) estado.sessao = renovada;
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var e = new Error(j.mensagem || 'Não foi possível concluir. Tente novamente.');
          e.status = r.status; e.codigo = j.erro;
          // Sessão expirou (ou o bot reiniciou): volta para a tela do PIN
          if (e.codigo === 'pin_necessario' && estado.logado) bloquear();
          throw e;
        }
        return j;
      });
    });
  }

  var timerToast = null;
  function toast(texto, erro) {
    var t = $('toast');
    t.textContent = texto;
    t.className = 'toast' + (erro ? ' erro' : '');
    t.hidden = false;
    clearTimeout(timerToast);
    timerToast = setTimeout(function () { t.hidden = true; }, Math.max(3800, texto.length * 60));   // mensagem longa, mais tempo para ler
    try {
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred(erro ? 'error' : 'success');
    } catch (e) { /* sem vibração */ }
  }

  function confirmar(mensagem, ok) {
    if (tg && tg.showConfirm && tg.isVersionAtLeast && tg.isVersionAtLeast('6.2')) {
      tg.showConfirm(mensagem, function (sim) { if (sim) ok(); });
    } else if (window.confirm(mensagem)) {
      ok();
    }
  }

  // Desabilita o botão durante a chamada (evita lançamento duplicado por toque duplo).
  function enviar(botao, promessa) {
    if (botao) botao.disabled = true;
    return promessa.then(function (r) { if (botao) botao.disabled = false; return r; },
      function (e) { if (botao) botao.disabled = false; throw e; });
  }
  function falha(e) { toast(e.message || 'Algo deu errado.', true); }

  // Aceita "29,90", "29.90", "1.299,90", "R$ 8,5". Devolve número ou null.
  function parseValor(txt) {
    var t = String(txt || '').replace(/R\$/i, '').replace(/\s/g, '');
    if (!t) return null;
    if (t.indexOf(',') >= 0) t = t.replace(/\./g, '').replace(',', '.');
    else if ((t.match(/\./g) || []).length > 1) t = t.replace(/\./g, '');
    if (!/^\d+(\.\d{1,2})?$/.test(t)) return null;
    var v = parseFloat(t);
    return (isFinite(v) && v > 0) ? v : null;
  }

  function marcarInvalido(input, invalido) {
    if (invalido) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
  }

  function dataLocal(d) {
    var m = d.getMonth() + 1, dia = d.getDate();
    return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (dia < 10 ? '0' : '') + dia;
  }

  // ── Sessão / login ─────────────────────────────────────────────────────────
  function aviso(texto, erro) {
    var a = $('aviso');
    a.textContent = texto;
    a.className = 'aviso' + (erro ? ' erro' : '');
    a.hidden = !texto;
  }

  function iniciar() {
    $('tela-login').hidden = true;
    $('tela-pin').hidden = true;
    aviso('Carregando…', false);
    api('GET', '/api/me').then(function (me) {
      aviso('', false);
      estado.me = me;
      if (me.status !== 'admin' && me.status !== 'ativo') mostrarLogin(me);
      else if (me.bloqueado) mostrarPin('verificar', me);
      else if (me.criar_pin) mostrarPin('criar', me);
      else entrar(me);
    }).catch(function (e) {
      aviso(e.status === 401
        ? 'Acesso negado. Abra a Carteira pelo botão dentro do Telegram.'
        : 'Não foi possível conectar. Tente novamente.', true);
    });
  }

  function mostrarLogin(me) {
    $('app').hidden = true;
    $('tabs').hidden = true;
    $('tela-login').hidden = false;
    $('login-quem').textContent = (me.nome ? me.nome + ' · ' : '') + 'ID ' + me.id;
    var msg = $('login-msg'), botao = $('pedir-acesso');
    botao.hidden = false;
    botao.disabled = false;
    if (me.status === 'negado') {
      msg.textContent = 'O seu acesso a esta carteira foi bloqueado.';
      botao.hidden = true;
    } else if (me.cadastro_aberto) {
      // Cadastro livre: a conta do Telegram já identifica a pessoa, sem e-mail nem senha
      msg.textContent = 'Crie a sua carteira de gastos, com saldo, lançamentos e lista de compras. '
        + 'O acesso é feito pela sua conta do Telegram, sem senha.';
      botao.textContent = 'Criar minha carteira';
      botao.dataset.acao = 'pedir';
    } else if (me.status === 'pendente') {
      msg.textContent = 'Pedido enviado. Aguarde o administrador liberar o seu acesso.';
      botao.textContent = 'Verificar novamente';
      botao.dataset.acao = 'verificar';
    } else {
      msg.textContent = 'Os cadastros estão fechados. Você pode pedir acesso ao administrador.';
      botao.textContent = 'Pedir acesso';
      botao.dataset.acao = 'pedir';
    }
  }

  $('pedir-acesso').addEventListener('click', function () {
    var botao = this;
    if (botao.dataset.acao === 'verificar') { iniciar(); return; }
    var AVISOS = {
      limite: 'Os cadastros estão indisponíveis no momento (limite de usuários).',
      muitos: 'Muitos cadastros agora. Tente novamente em alguns minutos.',
      fechado: 'Os cadastros acabaram de ser fechados. Peça acesso ao administrador.'
    };
    enviar(botao, api('POST', '/api/acesso/pedir', {})).then(function (r) {
      if (AVISOS[r.resultado]) toast(AVISOS[r.resultado], true);
      else if (r.status === 'ativo') toast('Carteira criada! Dica: crie um PIN na aba Conta.', false);
      else toast('Pedido enviado ao administrador.', false);
      iniciar();
    }).catch(falha);
  });

  // ── PIN ────────────────────────────────────────────────────────────────────
  function bloquear() {
    estado.sessao = null;
    estado.logado = false;
    iniciar();
  }

  function erroPin(texto) {
    var e = $('pin-erro');
    e.textContent = texto || '';
    e.hidden = !texto;
  }

  function soNumeros(input) {
    // Só mexe no valor quando há algo a remover: reescrever o valor a cada tecla reinicia o teclado
    // virtual (IME) em alguns aparelhos e faz o teclado sumir no meio da digitação.
    input.addEventListener('input', function () {
      var limpo = input.value.replace(/[^0-9]/g, '');
      if (limpo !== input.value) input.value = limpo;
    });
  }
  ['pin-campo', 'pin-conf', 'pc-atual', 'pc-novo', 'pc-conf'].forEach(function (id) { soNumeros($(id)); });

  function mostrarPin(modo, me) {
    estado.modoPin = modo;
    estado.logado = false;
    $('app').hidden = true;
    $('tabs').hidden = true;
    $('tela-login').hidden = true;
    $('tela-pin').hidden = false;
    var criar = modo === 'criar';
    $('pin-titulo').textContent = criar ? 'Crie seu PIN' : 'Digite seu PIN';
    $('pin-msg').textContent = criar
      ? 'Escolha de 4 a 8 números para proteger a sua carteira. Você vai digitá-lo sempre que abrir o app.'
      : (me && me.nome ? 'Olá, ' + me.nome + '.' : '');
    $('pin-conf-label').hidden = !criar;
    $('pin-enviar').textContent = criar ? 'Criar PIN' : 'Entrar';
    $('pin-campo').value = '';
    $('pin-conf').value = '';
    erroPin('');
    try { $('pin-campo').focus(); } catch (e) { /* sem foco */ }
  }

  $('form-pin').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var campo = $('pin-campo'), v = campo.value, criar = estado.modoPin === 'criar';
    if (!/^[0-9]{4,8}$/.test(v)) { erroPin('Use de 4 a 8 números.'); return; }
    if (criar && v !== $('pin-conf').value) { erroPin('Os dois PINs não são iguais.'); return; }
    erroPin('');
    enviar($('pin-enviar'), api('POST', criar ? '/api/pin/definir' : '/api/pin/verificar', { pin: v }))
      .then(function (r) {
        estado.sessao = r.sessao;
        campo.value = ''; $('pin-conf').value = '';
        iniciar();
      }).catch(function (e) {
        erroPin(e.message);
        campo.value = ''; $('pin-conf').value = '';
        campo.focus();
      });
  });

  // Seção "PIN de segurança" da aba Conta
  function atualizarPinConta() {
    var definido = estado.pinDefinido, admin = !!(estado.me && estado.me.admin);
    $('pin-status').textContent = definido
      ? 'PIN ativo: o app pede o PIN ao abrir e depois de alguns minutos parado.'
      : 'Sem PIN. Recomendado criar um para proteger seus dados.';
    $('pc-atual-label').hidden = !definido;
    $('pc-salvar').textContent = definido ? 'Alterar PIN' : 'Criar PIN';
    $('btn-bloquear').hidden = !definido;
    $('btn-remover-pin').hidden = !definido || admin;
  }

  $('form-pin-conta').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var definido = estado.pinDefinido, atual = $('pc-atual'), novo = $('pc-novo'), conf = $('pc-conf');
    if (definido && !/^[0-9]{4,8}$/.test(atual.value)) { toast('Digite o PIN atual.', true); atual.focus(); return; }
    if (!/^[0-9]{4,8}$/.test(novo.value)) { toast('O novo PIN deve ter de 4 a 8 números.', true); novo.focus(); return; }
    if (novo.value !== conf.value) { toast('Os dois PINs não são iguais.', true); conf.focus(); return; }
    var chamada = definido
      ? api('POST', '/api/pin/alterar', { atual: atual.value, novo: novo.value })
      : api('POST', '/api/pin/definir', { pin: novo.value });
    enviar($('pc-salvar'), chamada).then(function (r) {
      estado.sessao = r.sessao;
      estado.pinDefinido = true;
      atual.value = ''; novo.value = ''; conf.value = '';
      atualizarPinConta();
      toast(definido ? 'PIN alterado.' : 'PIN criado.', false);
    }).catch(function (e) { atual.value = ''; falha(e); });
  });

  $('btn-bloquear').addEventListener('click', bloquear);

  $('btn-remover-pin').addEventListener('click', function () {
    var atual = $('pc-atual');
    if (!/^[0-9]{4,8}$/.test(atual.value)) { toast('Digite o PIN atual para removê-lo.', true); atual.focus(); return; }
    confirmar('Remover o PIN? O app deixará de pedir o PIN ao abrir.', function () {
      api('POST', '/api/pin/remover', { atual: atual.value }).then(function () {
        estado.pinDefinido = false;
        estado.sessao = null;
        atual.value = '';
        atualizarPinConta();
        toast('PIN removido.', false);
      }).catch(function (e) { atual.value = ''; falha(e); });
    });
  });

  // Bloqueia sozinho se o app ficou em segundo plano por mais de 1 minuto
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { estado.ocultoEm = Date.now(); return; }
    if (estado.logado && estado.pinDefinido && estado.ocultoEm && Date.now() - estado.ocultoEm > 60000) bloquear();
  });

  function entrar(me) {
    estado.logado = true;
    estado.pinDefinido = !!me.pin_definido;
    atualizarPinConta();
    estado.categorias = me.categorias || [];
    construirChips('chips-gasto', 'catGasto');
    construirChips('chips-final', 'catFinal');
    construirChips('chips-fixa', 'catFixa');
    $('bloco-admin').hidden = !me.admin;
    $('nav-investimentos').hidden = false;   // todos têm a aba: o administrador na planilha, os demais no bot
    $('conta-quem').textContent = (me.nome ? me.nome + ' · ' : '') + 'ID ' + me.id + (me.admin ? ' · administrador' : '');
    $('gasto-data').value = dataLocal(new Date());
    $('gasto-data').max = dataLocal(new Date());
    setSaldo(me.saldo);
    $('app').hidden = false;
    $('tabs').hidden = false;
    mudarAba('resumo');
  }

  function setSaldo(v) {
    if (typeof v !== 'number') return;
    estado.saldo = v;
    $('saldo').textContent = moeda(v);
    $('conta-saldo').textContent = moeda(v);
  }

  // ── Abas ───────────────────────────────────────────────────────────────────
  function mudarAba(nome) {
    estado.aba = nome;
    ['resumo', 'lancar', 'lista', 'agenda', 'conta', 'investimentos'].forEach(function (a) { $('aba-' + a).hidden = (a !== nome); });
    var botoes = document.querySelectorAll('#tabs button');
    for (var i = 0; i < botoes.length; i++) {
      botoes[i].classList.toggle('ativa', botoes[i].dataset.aba === nome);
      if (botoes[i].dataset.aba === nome) botoes[i].setAttribute('aria-current', 'page');
      else botoes[i].removeAttribute('aria-current');
    }
    window.scrollTo(0, 0);
    if (nome === 'resumo' && estado.resumoDesatualizado) carregarResumo();
    if (nome === 'lista') carregarLista();
    if (nome === 'agenda') carregarAgenda();
    if (nome === 'conta') carregarConta();
    if (nome === 'investimentos') carregarInvestimentos();
  }

  document.querySelectorAll('#tabs button').forEach(function (b) {
    b.addEventListener('click', function () { mudarAba(b.dataset.aba); });
  });

  // ── Chips de categoria (grupo de rádio) ────────────────────────────────────
  function construirChips(idBox, chaveEstado) {
    var box = $(idBox);
    limpar(box);
    estado[chaveEstado] = null;
    estado.categorias.forEach(function (c) {
      var b = h('button', '', c.rotulo);
      b.type = 'button';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', 'false');
      b.addEventListener('click', function () {
        estado[chaveEstado] = c.chave;
        var todos = box.querySelectorAll('button');
        for (var i = 0; i < todos.length; i++) todos[i].setAttribute('aria-checked', todos[i] === b ? 'true' : 'false');
      });
      box.appendChild(b);
    });
  }

  // ── Resumo (dashboard) ─────────────────────────────────────────────────────
  function avisoResumo(texto, erro) {
    var a = $('aviso-resumo');
    a.textContent = texto;
    a.className = 'aviso' + (erro ? ' erro' : '');
    a.hidden = !texto;
  }

  function carregarResumo() {
    var id = ++estado.req;
    avisoResumo('Carregando…', false);
    $('conteudo').hidden = true;
    atualizarNavegacao();
    api('GET', '/api/dashboard?mes=' + estado.mes + '&ano=' + estado.ano).then(function (dados) {
      if (id !== estado.req) return; // resposta de uma navegação antiga
      estado.dados = dados;
      estado.resumoDesatualizado = false;
      avisoResumo('', false);
      $('conteudo').hidden = false;
      desenhar(dados);
      if (ehMesAtual()) carregarPrevisao(); else $('bloco-previsao').hidden = true;
    }).catch(function (e) {
      if (id !== estado.req) return;
      avisoResumo(e.message || 'Não foi possível carregar os dados.', true);
    });
  }

  function ehMesAtual() {
    return estado.mes === hoje.getMonth() + 1 && estado.ano === hoje.getFullYear();
  }

  function carregarPrevisao() {
    api('GET', '/api/previsao').then(desenharPrevisao).catch(function () {
      $('bloco-previsao').hidden = true;
    });
  }

  function desenharPrevisao(d) {
    var ul = $('previsao-linhas');
    limpar(ul);
    function linha(rotulo, valor) {
      var li = h('li'), info = h('span', 'info');
      info.appendChild(h('span', 'cat', rotulo));
      li.appendChild(info);
      li.appendChild(h('span', 'val', moeda(valor)));
      ul.appendChild(li);
    }
    linha('Saldo atual', d.saldo_atual);
    linha('Contas fixas', -d.contas_fixas);
    linha('Média de gastos variáveis', -d.media_gastos_variaveis);
    linha('A receber (parcelas)', d.receber_previsto);
    $('previsao-resultado').textContent = 'Previsão para ' + d.mes_nome + ': ' + moeda(d.previsao);
    $('bloco-previsao').hidden = false;
  }

  function baixarRelatorio() {
    var botao = $('btn-relatorio');
    botao.disabled = true;
    var headers = { 'X-Telegram-Init-Data': tg ? tg.initData : '' };
    if (estado.sessao) headers['X-Sessao'] = estado.sessao;
    fetch('/api/relatorio?mes=' + estado.mes + '&ano=' + estado.ano, { method: 'GET', cache: 'no-store', headers: headers })
      .then(function (r) {
        var renovada = r.headers.get('X-Sessao');
        if (renovada) estado.sessao = renovada;
        if (!r.ok) {
          return r.json().catch(function () { return {}; }).then(function (j) {
            throw new Error(j.mensagem || 'Não foi possível gerar o relatório.');
          });
        }
        return r.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = 'carteira-' + String(estado.mes).padStart(2, '0') + '-' + estado.ano + '.pdf';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
      })
      .catch(function (e) { toast(e.message || 'Não foi possível gerar o relatório.', true); })
      .then(function () { botao.disabled = false; });
  }
  $('btn-relatorio').addEventListener('click', baixarRelatorio);

  function atualizarNavegacao() {
    $('mes-nome').textContent = nomeMes(estado.mes, estado.ano);
    $('next').disabled = estado.ano === hoje.getFullYear() && estado.mes === hoje.getMonth() + 1;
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
    carregarResumo();
  }

  function desenhar(d) {
    setSaldo(d.saldo);
    $('gasto').textContent = moeda(d.total_mes);
    desenharDelta(d);
    desenharCategorias(d);
    desenharDias(d);
    desenharMeses(d);
    desenharLancamentos(d);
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
      li.appendChild(h('span', 'valor', moeda(c.total)));
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }

  // Gráfico de barras em SVG. itens: [{rotulo, valor, descricao, destaque, mostrarRotulo}]
  // larguraMax (opcional): limita a largura da barra quando há poucas (ex.: 3 anos).
  function graficoBarras(box, leitura, itens, rotuloEixo, larguraMax) {
    limpar(box);
    var W = 320, H = 120, base = 100, topo = 8;
    var max = 0;
    itens.forEach(function (i) { if (i.valor > max) max = i.valor; });
    var svg = s('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'group', 'aria-label': rotuloEixo });
    svg.appendChild(s('line', { x1: 0, y1: base, x2: W, y2: base, stroke: 'currentColor', 'stroke-opacity': '.2' }));

    var passo = W / itens.length, larg = Math.max(2, Math.min(passo * 0.68, larguraMax || Infinity));
    itens.forEach(function (it, idx) {
      var altura = max > 0 ? (it.valor / max) * (base - topo) : 0;
      var minimo = it.valor > 0 ? 1.5 : 0;
      var x = idx * passo + (passo - larg) / 2;
      var barra = s('rect', {
        x: x, y: base - Math.max(altura, minimo), width: larg, height: Math.max(altura, minimo),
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
        rotulo: String(dia), valor: v, destaque: v > 0, mostrarRotulo: dia === 1 || dia % 5 === 0,
        descricao: 'Dia ' + dia + ': ' + (v > 0 ? moeda(v) : 'sem gastos')
      });
    }
    $('leitura-dias').textContent = d.dias.length ? 'Toque numa barra para ver o valor.' : 'Nenhum gasto neste mês.';
    graficoBarras($('grafico-dias'), $('leitura-dias'), itens, 'Gastos por dia');
  }

  function desenharMeses(d) {
    var itens = d.historico.map(function (m, idx) {
      return {
        rotulo: m.rotulo, valor: m.total, destaque: idx === d.historico.length - 1, mostrarRotulo: true,
        descricao: nomeMes(m.mes, m.ano) + ': ' + moeda(m.total)
      };
    });
    $('leitura-meses').textContent = 'Toque numa barra para ver o valor.';
    graficoBarras($('grafico-meses'), $('leitura-meses'), itens, 'Gastos dos últimos 6 meses');
  }

  function desenharLancamentos(d) {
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
      li.appendChild(h('span', 'val', moeda(g.valor)));
      var del = h('button', 'excluir', '🗑');
      del.type = 'button';
      del.setAttribute('aria-label', 'Excluir gasto de ' + moeda(g.valor));
      del.addEventListener('click', function () { excluirGasto(g); });
      li.appendChild(del);
      ul.appendChild(li);
    });
    if (!estado.todos && d.gastos.length > LIMITE_LISTA) {
      mais.hidden = false;
      mais.textContent = 'Ver todos (' + d.gastos.length + ')';
    } else {
      mais.hidden = true;
    }
  }

  function excluirGasto(g) {
    confirmar('Excluir este gasto de ' + moeda(g.valor) + '? O valor volta para o saldo.', function () {
      api('DELETE', '/api/gastos/' + g.id).then(function (r) {
        setSaldo(r.saldo);
        toast('Gasto excluído.', false);
        carregarResumo();
      }).catch(falha);
    });
  }

  $('prev').addEventListener('click', function () { mover(-1); });
  $('next').addEventListener('click', function () { mover(1); });
  $('mais').addEventListener('click', function () { estado.todos = true; desenharLancamentos(estado.dados); });

  // ── Lançar gasto ───────────────────────────────────────────────────────────
  $('form-gasto').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var campoValor = $('gasto-valor');
    var valor = parseValor(campoValor.value);
    marcarInvalido(campoValor, valor === null);
    if (!estado.catGasto) { toast('Escolha uma categoria.', true); return; }
    if (valor === null) { toast('Informe o valor no formato 29,90.', true); campoValor.focus(); return; }
    var corpo = {
      categoria: estado.catGasto, valor: valor,
      descricao: $('gasto-desc').value, data: $('gasto-data').value || null
    };
    enviar(ev.submitter || this.querySelector('button[type=submit]'), api('POST', '/api/gastos', corpo))
      .then(function (r) {
        setSaldo(r.saldo);
        estado.resumoDesatualizado = true;
        campoValor.value = '';
        $('gasto-desc').value = '';
        toast('Gasto de ' + moeda(valor) + ' lançado. Saldo: ' + moeda(r.saldo), false);
      }).catch(falha);
  });

  // ── Lista de compras ───────────────────────────────────────────────────────
  function carregarLista() {
    api('GET', '/api/lista').then(desenharItens).catch(falha);
  }

  function desenharItens(d) {
    setSaldo(d.saldo);
    var ul = $('itens');
    limpar(ul);
    if (!d.itens.length) ul.appendChild(h('li', 'vazio', 'A lista está vazia.'));
    d.itens.forEach(function (it) {
      var li = h('li');
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', it.nome));
      info.appendChild(h('span', 'sub', it.quantidade + ' × ' + moeda(it.valor_unit)));
      li.appendChild(info);
      li.appendChild(h('span', 'val', moeda(it.subtotal)));
      var del = h('button', 'excluir', '🗑');
      del.type = 'button';
      del.setAttribute('aria-label', 'Remover ' + it.nome);
      del.addEventListener('click', function () {
        api('DELETE', '/api/lista/' + it.id).then(desenharItens).catch(falha);
      });
      li.appendChild(del);
      ul.appendChild(li);
    });
    $('itens-total').textContent = d.itens.length ? 'Total: ' + moeda(d.total) : '';
    $('acoes-lista').hidden = !d.itens.length || !$('form-finalizar').hidden;
    if (!d.itens.length) $('form-finalizar').hidden = true;
  }

  $('form-item').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var nome = $('item-nome'), valorEl = $('item-valor'), qtdEl = $('item-qtd');
    var valor = parseValor(valorEl.value);
    var qtd = parseInt(qtdEl.value, 10);
    marcarInvalido(nome, !nome.value.trim());
    marcarInvalido(valorEl, valor === null);
    if (!nome.value.trim()) { toast('Informe o nome do item.', true); nome.focus(); return; }
    if (valor === null) { toast('Informe o valor no formato 8,50.', true); valorEl.focus(); return; }
    if (!(qtd >= 1 && qtd <= 999)) { toast('A quantidade deve ficar entre 1 e 999.', true); qtdEl.focus(); return; }
    enviar(ev.submitter || this.querySelector('button[type=submit]'),
      api('POST', '/api/lista', { nome: nome.value, valor_unit: valor, quantidade: qtd }))
      .then(function (d) {
        nome.value = ''; valorEl.value = ''; qtdEl.value = '1';
        desenharItens(d);
        nome.focus();
      }).catch(falha);
  });

  // ── Câmera própria ──────────────────────────────────────────────────────────
  // O WebView do Telegram no Android ignora capture="environment" no <input type="file">
  // e sempre abre a galeria (bug conhecido do Telegram). Pra garantir a câmera de verdade,
  // abrimos o stream com getUserMedia e capturamos o frame num <canvas>.
  var cameraStream = null, cameraDestino = null;

  function abrirCamera(destino) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      (destino === 'recibo' ? $('foto-recibo-input') : $('foto-input')).click();
      return;
    }
    cameraDestino = destino;
    $('camera-erro').hidden = true;
    $('camera-modal').hidden = false;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false }).then(function (stream) {
      cameraStream = stream;
      var video = $('camera-video');
      video.srcObject = stream;
      // autoplay sozinho falha silenciosamente (tela preta) em alguns WebViews
      // (ex.: Telegram Android) quando o srcObject é atribuído depois do atributo já lido.
      video.play().catch(function () {});
    }).catch(function () {
      $('camera-erro').textContent = 'Não consegui acessar a câmera. Use "escolher da galeria" abaixo do botão.';
      $('camera-erro').hidden = false;
    });
  }

  function fecharCamera() {
    if (cameraStream) { cameraStream.getTracks().forEach(function (t) { t.stop(); }); cameraStream = null; }
    $('camera-video').srcObject = null;
    $('camera-modal').hidden = true;
    cameraDestino = null;
  }

  $('camera-cancelar').addEventListener('click', fecharCamera);
  $('camera-capturar').addEventListener('click', function () {
    var video = $('camera-video');
    if (!video.videoWidth) return;
    var canvas = $('camera-canvas');
    canvas.width = video.videoWidth; canvas.height = video.videoHeight;
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(function (blob) {
      var destino = cameraDestino;
      fecharCamera();
      if (!blob) return;
      if (destino === 'recibo') processarFotoRecibo(blob); else processarFotoEtiqueta(blob);
    }, 'image/jpeg', 0.92);
  });

  // Libera a câmera se o app for pra segundo plano (ex.: troca de app, bloqueio automático)
  document.addEventListener('visibilitychange', function () {
    if (document.hidden && cameraStream) fecharCamera();
  });

  // ── Foto da etiqueta (leitura por IA no servidor) ──────────────────────────
  var LADO_FOTO = 1280;

  // Reduz a foto no celular antes de enviar: mais rápido e dentro do limite do servidor
  function reduzirFoto(arquivo, ladoMax) {
    ladoMax = ladoMax || LADO_FOTO;
    function desenhar(fonte, largura, altura) {
      var escala = Math.min(1, ladoMax / Math.max(largura, altura));
      var canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(largura * escala));
      canvas.height = Math.max(1, Math.round(altura * escala));
      canvas.getContext('2d').drawImage(fonte, 0, 0, canvas.width, canvas.height);
      return new Promise(function (ok, erro) {
        canvas.toBlob(function (b) { b ? ok(b) : erro(new Error('canvas')); }, 'image/jpeg', 0.85);
      });
    }
    if (window.createImageBitmap) {
      return createImageBitmap(arquivo).then(function (bmp) {
        return desenhar(bmp, bmp.width, bmp.height).then(function (b) { if (bmp.close) bmp.close(); return b; });
      });
    }
    return new Promise(function (ok, erro) {
      var url = URL.createObjectURL(arquivo), img = new Image();
      img.onload = function () { desenhar(img, img.naturalWidth, img.naturalHeight).then(ok, erro); URL.revokeObjectURL(url); };
      img.onerror = function () { URL.revokeObjectURL(url); erro(new Error('imagem')); };
      img.src = url;
    });
  }

  function processarFotoEtiqueta(arquivo) {
    var msg = $('foto-msg'), botao = $('btn-foto');
    msg.textContent = 'Lendo a etiqueta…';
    botao.disabled = true;
    reduzirFoto(arquivo).then(function (blob) {
      return api('POST', '/api/lista/foto', blob);
    }).then(function (r) {
      botao.disabled = false;
      // A IA só PREENCHE o formulário: a pessoa confere e confirma em "Adicionar"
      if (r.nome) $('item-nome').value = r.nome;
      if (r.valor !== null) $('item-valor').value = r.valor.toFixed(2).replace('.', ',');
      marcarInvalido($('item-nome'), false); marcarInvalido($('item-valor'), false);
      var partes = ['Li: ' + (r.nome || 'nome não identificado') + (r.valor !== null ? ' · ' + moeda(r.valor) : ' · preço não identificado')];
      if (r.por_kg) partes.push('Preço por kg: ajuste o valor se for pesar.');
      if (r.valor === null) partes.push('Preencha o valor.');
      partes.push('Confira antes de adicionar. Leituras restantes hoje: ' + r.restantes + '.');
      msg.textContent = partes.join(' ');
      (r.valor === null ? $('item-valor') : $('item-qtd')).focus();
    }).catch(function (e) {
      botao.disabled = false;
      msg.textContent = '';
      toast(e.status ? e.message : 'Não consegui abrir essa foto. Tente tirar de novo.', true);
    });
  }

  $('btn-foto').addEventListener('click', function () { abrirCamera('etiqueta'); });
  $('btn-foto-galeria').addEventListener('click', function () { $('foto-input').click(); });
  $('foto-input').addEventListener('change', function () {
    var arquivo = this.files && this.files[0];
    this.value = '';   // permite escolher a mesma foto de novo
    if (arquivo) processarFotoEtiqueta(arquivo);
  });

  // ── Foto do cupom fiscal (vários itens numa foto só) ────────────────────────
  var LADO_FOTO_RECIBO = 1600;
  var itensRecibo = [];

  function desenharRecibo(itens) {
    itensRecibo = itens;
    var ul = $('recibo-itens');
    limpar(ul);
    itens.forEach(function (it, i) {
      var li = h('li', 'recibo-item');
      var check = document.createElement('input');
      check.type = 'checkbox'; check.checked = true; check.dataset.i = i;
      var nome = document.createElement('input');
      nome.type = 'text'; nome.value = it.nome; nome.maxLength = 80;
      var valor = document.createElement('input');
      valor.type = 'text'; valor.inputMode = 'decimal'; valor.value = it.valor.toFixed(2).replace('.', ',');
      var qtd = document.createElement('input');
      qtd.type = 'number'; qtd.inputMode = 'numeric'; qtd.min = '1'; qtd.max = '999'; qtd.value = '1';
      [nome, valor, qtd].forEach(function (campo) { campo.addEventListener('input', atualizarTotalRecibo); });
      check.addEventListener('change', atualizarTotalRecibo);
      li.appendChild(check); li.appendChild(nome); li.appendChild(valor); li.appendChild(qtd);
      li._campos = { check: check, nome: nome, valor: valor, qtd: qtd };
      ul.appendChild(li);
    });
    atualizarTotalRecibo();
    $('bloco-recibo').hidden = false;
  }

  function atualizarTotalRecibo() {
    var total = 0;
    Array.prototype.forEach.call($('recibo-itens').children, function (li) {
      if (!li._campos || !li._campos.check.checked) return;
      var v = parseValor(li._campos.valor.value), q = parseInt(li._campos.qtd.value, 10);
      if (v !== null && q >= 1) total += v * q;
    });
    $('recibo-total').textContent = 'Total marcado: ' + moeda(total);
  }

  function coletarItensRecibo() {
    var itens = [];
    Array.prototype.forEach.call($('recibo-itens').children, function (li) {
      if (!li._campos || !li._campos.check.checked) return;
      var nome = li._campos.nome.value.trim();
      var valor = parseValor(li._campos.valor.value);
      var qtd = parseInt(li._campos.qtd.value, 10);
      if (nome && valor !== null && qtd >= 1) itens.push({ nome: nome, valor_unit: valor, quantidade: qtd });
    });
    return itens;
  }

  function fecharRecibo() {
    $('bloco-recibo').hidden = true;
    limpar($('recibo-itens'));
    itensRecibo = [];
  }

  function processarFotoRecibo(arquivo) {
    var msg = $('recibo-msg'), botao = $('btn-foto-recibo');
    msg.textContent = 'Lendo o cupom…';
    botao.disabled = true;
    reduzirFoto(arquivo, LADO_FOTO_RECIBO).then(function (blob) {
      return api('POST', '/api/lista/foto-recibo', blob);
    }).then(function (r) {
      botao.disabled = false;
      msg.textContent = 'Encontrei ' + r.itens.length + ' item(ns). Confira antes de adicionar. '
        + 'Leituras restantes hoje: ' + r.restantes + '.';
      desenharRecibo(r.itens);
    }).catch(function (e) {
      botao.disabled = false;
      msg.textContent = '';
      toast(e.status ? e.message : 'Não consegui abrir essa foto. Tente tirar de novo.', true);
    });
  }

  $('btn-foto-recibo').addEventListener('click', function () { abrirCamera('recibo'); });
  $('btn-foto-recibo-galeria').addEventListener('click', function () { $('foto-recibo-input').click(); });
  $('foto-recibo-input').addEventListener('change', function () {
    var arquivo = this.files && this.files[0];
    this.value = '';
    if (arquivo) processarFotoRecibo(arquivo);
  });

  $('btn-recibo-adicionar').addEventListener('click', function () {
    var itens = coletarItensRecibo();
    if (!itens.length) { toast('Marque ao menos um item.', true); return; }
    enviar($('btn-recibo-adicionar'), api('POST', '/api/lista/lote', { itens: itens })).then(function (d) {
      desenharItens(d);
      $('recibo-msg').textContent = '';
      fecharRecibo();
      estado.resumoDesatualizado = true;
      toast('Itens adicionados à lista.', false);
    }).catch(falha);
  });
  $('btn-recibo-cancelar').addEventListener('click', fecharRecibo);

  $('btn-finalizar').addEventListener('click', function () {
    $('form-finalizar').hidden = false;
    $('acoes-lista').hidden = true;
  });
  $('fin-cancelar').addEventListener('click', function () {
    $('form-finalizar').hidden = true;
    $('acoes-lista').hidden = false;
  });
  $('btn-limpar').addEventListener('click', function () {
    confirmar('Apagar todos os itens da lista?', function () {
      api('POST', '/api/lista/limpar', {}).then(desenharItens).catch(falha);
    });
  });
  $('form-finalizar').addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (!estado.catFinal) { toast('Escolha a categoria do gasto.', true); return; }
    var corpo = { categoria: estado.catFinal, abater: $('fin-abater').checked, salvar: $('fin-salvar').checked };
    enviar(ev.submitter || this.querySelector('button[type=submit]'), api('POST', '/api/lista/finalizar', corpo))
      .then(function (r) {
        $('form-finalizar').hidden = true;
        estado.resumoDesatualizado = true;
        toast('Compra de ' + moeda(r.total) + ' finalizada.' + (r.abatido ? ' Saldo: ' + moeda(r.saldo) : ''), false);
        carregarLista();
      }).catch(falha);
  });

  // ── Conta (saldo e usuários) ───────────────────────────────────────────────
  function carregarConta() {
    api('GET', '/api/me').then(function (me) {
      setSaldo(me.saldo);
      estado.pinDefinido = !!me.pin_definido;
      atualizarPinConta();
    }).catch(falha);
    if (estado.me && estado.me.admin) carregarUsuarios();
  }

  $('form-saldo').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var campo = $('saldo-valor'), valor = parseValor(campo.value);
    marcarInvalido(campo, valor === null);
    if (valor === null) { toast('Informe o valor no formato 500,00.', true); campo.focus(); return; }
    enviar(ev.submitter || this.querySelector('button[type=submit]'), api('POST', '/api/saldo/adicionar', { valor: valor }))
      .then(function (r) {
        setSaldo(r.saldo);
        campo.value = '';
        estado.resumoDesatualizado = true;
        toast('Saldo atualizado: ' + moeda(r.saldo), false);
      }).catch(falha);
  });

  $('btn-zerar').addEventListener('click', function () {
    confirmar('Zerar o saldo? Os gastos já lançados não são apagados.', function () {
      api('POST', '/api/saldo/zerar', { confirmar: true }).then(function (r) {
        setSaldo(r.saldo);
        estado.resumoDesatualizado = true;
        toast('Saldo zerado.', false);
      }).catch(falha);
    });
  });

  // ── Administração de usuários ──────────────────────────────────────────────
  function carregarUsuarios() {
    api('GET', '/api/admin/usuarios').then(desenharUsuarios).catch(falha);
  }

  function desenharUsuarios(r) {
    estado.cadastroAberto = !!r.cadastro_aberto;
    $('cadastro-estado').textContent = r.cadastro_aberto
      ? 'Cadastro livre ligado: qualquer pessoa cria a própria carteira (limite de ' + r.limite_usuarios + ' usuários).'
      : 'Cadastro livre desligado: novos usuários precisam pedir acesso e você aprova.';
    $('btn-cadastro').textContent = r.cadastro_aberto ? 'Fechar cadastro' : 'Abrir cadastro';
    var ul = $('usuarios');
    limpar(ul);
    if (!r.usuarios.length) ul.appendChild(h('li', 'vazio', 'Nenhum usuário além de você.'));
    r.usuarios.forEach(function (u) {
      var li = h('li');
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', u.nome || 'Sem nome'));
      info.appendChild(h('span', 'sub', 'ID ' + u.id));
      li.appendChild(info);
      li.appendChild(h('span', 'selo ' + u.status, SELOS[u.status] || u.status));
      var botoes = h('span', 'botoes');
      if (u.status !== 'ativo') botoes.appendChild(botaoUsuario('✓', 'Aprovar ' + (u.nome || u.id), u.id, 'aprovar', 'ok'));
      if (u.status === 'pendente') botoes.appendChild(botaoUsuario('✕', 'Recusar ' + (u.nome || u.id), u.id, 'recusar', ''));
      if (u.pin) botoes.appendChild(botaoUsuario('🔑', 'Apagar o PIN de ' + (u.nome || u.id), u.id, 'resetpin', ''));
      if (u.status !== 'pendente') botoes.appendChild(botaoUsuario('🗑', 'Remover ' + (u.nome || u.id), u.id, 'remover', ''));
      li.appendChild(botoes);
      ul.appendChild(li);
    });
  }

  function botaoUsuario(simbolo, rotulo, id, acao, extra) {
    var b = h('button', 'excluir ' + extra, simbolo);
    b.type = 'button';
    b.setAttribute('aria-label', rotulo);
    b.addEventListener('click', function () {
      var executar = function () {
        api('POST', '/api/admin/usuarios/' + id + '/' + acao, {}).then(desenharUsuarios).catch(falha);
      };
      if (acao === 'remover') confirmar('Remover este usuário? Os dados dele ficam guardados.', executar);
      else if (acao === 'resetpin') confirmar('Apagar o PIN deste usuário? Ele poderá criar outro.', executar);
      else executar();
    });
    return b;
  }

  $('btn-cadastro').addEventListener('click', function () {
    var abrir = !estado.cadastroAberto;
    enviar($('btn-cadastro'), api('POST', '/api/admin/cadastro', { aberto: abrir })).then(function (r) {
      desenharUsuarios(r);
      toast(abrir ? 'Cadastro livre ligado.' : 'Cadastro livre desligado.', false);
    }).catch(falha);
  });

  $('form-usuario').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var idEl = $('usuario-id'), texto = idEl.value.trim();
    var valido = /^\d{1,15}$/.test(texto) && Number(texto) > 0;
    marcarInvalido(idEl, !valido);
    if (!valido) { toast('Informe o ID numérico do Telegram.', true); idEl.focus(); return; }
    enviar(ev.submitter || this.querySelector('button[type=submit]'),
      api('POST', '/api/admin/usuarios', { id: Number(texto), nome: $('usuario-nome').value }))
      .then(function (r) {
        idEl.value = ''; $('usuario-nome').value = '';
        desenharUsuarios(r);
        toast('Acesso liberado.', false);
      }).catch(falha);
  });

  // ── Investimentos: o administrador usa a planilha do OneDrive; os demais, dados guardados no bot ──
  function modoApp() { return !(estado.me && estado.me.admin); }
  // Mesma tela nos dois modos; só muda o endereço no servidor
  function rotaInv(sufixo) { return (modoApp() ? '/api/inv' : '/api/admin/investimentos') + sufixo; }

  // Esconde o que só faz sentido com planilha (conectar, atualizar, cripto) e mostra o aviso do suporte
  function prepararTelaApp() {
    ['inv-sem-config', 'inv-desconectado', 'inv-reautorizar', 'inv-atualizar', 'inv-atualizado',
      'inv-card-cripto', 'inv-sec-cripto'].forEach(function (id) { $(id).hidden = true; });
    $('inv-conteudo').hidden = false;
    $('inv-card-prov-br').hidden = false;
    $('inv-suporte').hidden = false;
    $('inv-novo').hidden = !$('form-lancamento').hidden;
  }

  function carregarInvestimentosApp() {
    prepararTelaApp();
    api('GET', '/api/inv').then(desenharInvestimentos).catch(falha);
    if (historicoEmUso()) carregarHistorico();
  }

  function carregarInvestimentos() {
    if (modoApp()) { carregarInvestimentosApp(); return; }
    api('GET', '/api/admin/onedrive/estado').then(function (st) {
      $('inv-sem-config').hidden = st.configurado;
      $('inv-desconectado').hidden = !st.configurado || st.conectado;
      $('inv-conteudo').hidden = !st.conectado;
      $('inv-reautorizar').hidden = !st.conectado || st.pode_gravar;
      $('inv-novo').hidden = !st.pode_gravar || !$('form-lancamento').hidden;
      if (!st.pode_gravar) $('form-lancamento').hidden = true;
      if (st.conectado) api('GET', '/api/investimentos').then(desenharInvestimentos).catch(falha);
      if (st.conectado && historicoEmUso()) carregarHistorico();   // voltou à aba com o histórico (ou gráficos) aberto
    }).catch(falha);
  }

  function desenharInvestimentos(d) {
    d = d || {};
    estado.inv = d;
    mostrarUltimoLancamento(d.ultimo_lancamento);
    $('inv-atualizado').textContent = d.atualizado_em
      ? 'Atualizado em ' + new Date(d.atualizado_em).toLocaleString('pt-BR')
      : 'Ainda não sincronizado. Toque em "Atualizar agora".';
    $('inv-total').textContent = moeda(d.total_geral || 0);
    $('inv-eua').textContent = dolar((d.carteira_eua || {}).total || 0);
    $('inv-brasil').textContent = moeda((d.carteira_brasil || {}).total || 0);
    $('inv-cripto').textContent = moeda((d.carteira_cripto || {}).total || 0);
    $('inv-dividendos').textContent = dolar((d.dividendos_eua || {}).total || 0);
    $('inv-imposto').textContent = dolar((d.imposto_eua || {}).total || 0);
    $('inv-prov-br').textContent = moeda((d.proventos_br || {}).total || 0);
    desenharPortfolio('inv-lista-eua', d.portfolio_eua || [], dolar, 'EUA');
    desenharPortfolio('inv-lista-brasil', d.portfolio_brasil || [], moeda, 'BR');
    desenharCripto('inv-lista-cripto', d.cripto || []);
    if (!$('inv-graficos').hidden) desenharGraficos();
  }

  // Cada papel abre o histórico filtrado por ele (compras, datas, valores)
  function desenharPortfolio(idLista, itens, formatar, mercado) {
    var ul = $(idLista);
    limpar(ul);
    if (!itens.length) { ul.appendChild(h('li', 'vazio', modoApp() ? 'Nenhuma posição ainda. Registre sua primeira compra em "Novo lançamento".' : 'Sem dados.')); return; }
    itens.forEach(function (it) {
      var li = h('li', 'clicavel');
      li.tabIndex = 0;
      li.setAttribute('role', 'button');
      li.setAttribute('aria-label', 'Ver o histórico de ' + it.ativo);
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', it.ativo));
      info.appendChild(h('span', 'sub', [it.tipo, it.segmento].filter(Boolean).join(' · ')));
      if (it.qtd > 0) info.appendChild(h('span', 'sub', enxuto(it.qtd, 8) + ' un. · preço médio ' + formatar(it.preco_medio)));
      li.appendChild(info);
      li.appendChild(h('span', 'val', formatar(it.total)));
      li.appendChild(h('span', 'pct', (it.pct * 100).toFixed(1) + '%'));
      var abrir = function () { abrirHistorico({ mercado: mercado, ativo: String(it.ativo).toUpperCase() }); };
      li.addEventListener('click', abrir);
      li.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); abrir(); }
      });
      ul.appendChild(li);
    });
  }

  function desenharCripto(idLista, itens) {
    var ul = $(idLista);
    limpar(ul);
    if (!itens.length) { ul.appendChild(h('li', 'vazio', 'Sem dados.')); return; }
    itens.forEach(function (it) {
      var li = h('li');
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', it.ativo));
      info.appendChild(h('span', 'sub', it.nome + ' · lucro ' + moeda(it.lucro)));
      li.appendChild(info);
      li.appendChild(h('span', 'val', moeda(it.atual)));
      ul.appendChild(li);
    });
  }

  function conectarOneDrive(botao) {
    enviar(botao, api('GET', '/api/admin/onedrive/conectar')).then(function (r) {
      if (tg && tg.openLink) tg.openLink(r.url); else window.open(r.url, '_blank');
    }).catch(falha);
  }
  $('inv-conectar').addEventListener('click', function () { conectarOneDrive($('inv-conectar')); });
  $('inv-reautorizar-btn').addEventListener('click', function () { conectarOneDrive($('inv-reautorizar-btn')); });

  // Autorização feita no navegador: ao voltar para o app (ou ao atualizar), confere de novo o estado
  // da conexão. Sem isso, o aviso "Autorizar gravação" só sumia ao trocar de aba.
  function conexaoPendente() { return !$('inv-reautorizar').hidden || !$('inv-desconectado').hidden; }
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && estado.aba === 'investimentos' && conexaoPendente()) carregarInvestimentos();
  });

  $('inv-atualizar').addEventListener('click', function () {
    enviar($('inv-atualizar'), api('POST', '/api/admin/investimentos/sincronizar', {}))
      .then(function (d) {
        desenharInvestimentos(d);
        if (conexaoPendente()) carregarInvestimentos();
        if (historicoEmUso()) carregarHistorico();
      }).catch(falha);
  });

  // ── Lançamentos (admin): o servidor grava na planilha do OneDrive ──────────
  // A planilha do administrador só tem compra EUA/Brasil e dividendo EUA; no bot há também venda e proventos do Brasil
  var TIPOS_LANC_PLANILHA = [
    { chave: 'compra_eua', rotulo: 'Compra EUA' },
    { chave: 'compra_br', rotulo: 'Compra Brasil' },
    { chave: 'dividendo_eua', rotulo: 'Dividendo EUA' }
  ];
  var TIPOS_LANC_APP = [
    { chave: 'compra_eua', rotulo: 'Compra EUA' },
    { chave: 'compra_br', rotulo: 'Compra Brasil' },
    { chave: 'venda_eua', rotulo: 'Venda EUA' },
    { chave: 'venda_br', rotulo: 'Venda Brasil' },
    { chave: 'dividendo_eua', rotulo: 'Dividendo EUA' },
    { chave: 'dividendo_br', rotulo: 'Dividendo Brasil' }
  ];
  function tiposLanc() { return modoApp() ? TIPOS_LANC_APP : TIPOS_LANC_PLANILHA; }
  function ehEua(t) { return /_eua$/.test(t || ''); }
  function ehCompra(t) { return /^compra_/.test(t || ''); }
  function ehVenda(t) { return /^venda_/.test(t || ''); }
  function ehDividendo(t) { return /^dividendo_/.test(t || ''); }
  estado.lanc = { tipo: null, totalManual: false, dolarManual: false, reqDolar: 0, dolarDia: '' };
  estado.inv = {};
  estado.avisosLanc = null;     // {id, itens}: avisos do último lançamento (só nesta sessão da tela)

  // Aceita "74,9158", "0.81676228", "1.299,90" (até 8 casas). Devolve número ou null.
  function parseNumero(txt, zeroOk) {
    var t = String(txt || '').replace(/R\$|US\$/gi, '').replace(/\s/g, '');
    if (!t) return null;
    if (t.indexOf(',') >= 0) t = t.replace(/\./g, '').replace(',', '.');
    else if ((t.match(/\./g) || []).length > 1) t = t.replace(/\./g, '');
    if (!/^\d+(\.\d{1,8})?$/.test(t)) return null;
    var v = parseFloat(t);
    return (isFinite(v) && (v > 0 || (zeroOk && v === 0))) ? v : null;
  }
  function numeroBr(v, casas) { return v.toFixed(casas).replace('.', ','); }

  function familiaLanc() { return /_br$/.test(estado.lanc.tipo || '') ? 'br' : 'eua'; }
  function ativosDoTipo() {
    var d = estado.inv || {};
    return (familiaLanc() === 'br' ? d.portfolio_brasil : d.portfolio_eua) || [];
  }

  function preencherLista(idLista, valores) {
    var dl = $(idLista), vistos = {};
    limpar(dl);
    valores.forEach(function (v) {
      if (!v || vistos[v]) return;
      vistos[v] = true;
      var o = document.createElement('option');
      o.value = v;
      dl.appendChild(o);
    });
  }

  function atualizarListasLanc() {
    var itens = ativosDoTipo();
    preencherLista('lc-ativos', itens.map(function (a) { return a.ativo; }));
    preencherLista('lc-classes', familiaLanc() === 'br' ? (modoApp() ? ['FII', 'AÇÃO', 'ETF', 'BDR'] : ['FII', 'AÇÃO'])
      : ['REIT', 'BOND', 'ETF'].concat(itens.map(function (a) { return a.tipo; })));
    preencherLista('lc-segmentos', itens.map(function (a) { return a.segmento; }));
  }

  // Ativo que já está no Portfólio: tipo e segmento vêm dele (o que o usuário digitou fica)
  function preencherDoAtivo() {
    var t = $('lc-ativo').value.trim().toUpperCase();
    var it = ativosDoTipo().filter(function (a) { return String(a.ativo).toUpperCase() === t; })[0];
    [['lc-classe', it && it.tipo], ['lc-segmento', it && it.segmento]].forEach(function (par) {
      var el = $(par[0]);
      if (par[1] && (!el.value || el.dataset.auto)) { el.value = par[1]; el.dataset.auto = '1'; }
      else if (!par[1] && el.dataset.auto) { el.value = ''; delete el.dataset.auto; }
    });
  }

  function buscarDolarLanc() {
    var L = estado.lanc, data = $('lc-data').value, campo = $('lc-dolar');
    if (!ehEua(L.tipo) || ehDividendo(L.tipo) || !data || L.dolarManual) return;
    var id = ++L.reqDolar;
    campo.value = ''; campo.placeholder = 'buscando…'; L.dolarDia = '';
    api('GET', rotaInv('/ptax?data=' + encodeURIComponent(data))).then(function (r) {
      if (id !== L.reqDolar || L.dolarManual) return;
      campo.value = numeroBr(r.dolar, 4);
      L.dolarDia = r.data_usada;
      previaLanc();
    }).catch(function () {
      if (id !== L.reqDolar) return;
      campo.placeholder = 'digite o dólar';
    });
  }

  function recalcularTotalLanc() {
    if (estado.lanc.totalManual) return;
    var p = parseNumero($('lc-preco').value), q = parseNumero($('lc-qtd').value);
    $('lc-total').value = (p !== null && q !== null) ? numeroBr(Math.round(p * q * 100) / 100, 2) : '';
  }

  function previaLanc() {
    var L = estado.lanc, p = $('lc-previa'), ativo = $('lc-ativo').value.trim().toUpperCase();
    p.textContent = '';
    if (!L.tipo || !ativo) return;
    var eua = ehEua(L.tipo), fmt = eua ? dolar : moeda;
    if (ehDividendo(L.tipo)) {
      var div = parseNumero($('lc-dividendo').value), imp = parseNumero($('lc-imposto').value || '0', true);
      if (div === null || imp === null) return;
      p.textContent = ativo + ': ' + (eua ? 'dividendo ' : 'provento ') + fmt(div) + ', imposto ' + fmt(imp) + ' (líquido ' + fmt(Math.max(div - imp, 0)) + ')';
      return;
    }
    var preco = parseNumero($('lc-preco').value), qtd = parseNumero($('lc-qtd').value);
    if (preco === null || qtd === null) return;
    var total = parseNumero($('lc-total').value) || Math.round(preco * qtd * 100) / 100;
    var texto = (ehVenda(L.tipo) ? 'Venda de ' : '') + qtd + ' × ' + ativo + ' a ' + fmt(preco) + ' = ' + fmt(total);
    var dol = parseNumero($('lc-dolar').value);
    if (eua && dol !== null) {
      texto += ' · dólar R$ ' + numeroBr(dol, 4) + ' (≈ ' + moeda(total * dol) + ')';
      var data = $('lc-data').value;
      if (L.dolarDia && data && L.dolarDia !== data) texto += ' · cotação de ' + dataBr(L.dolarDia);
    }
    p.textContent = texto;
  }

  function selecionarTipoLanc(chave) {
    var L = estado.lanc, antes = L.tipo ? familiaLanc() : null;
    L.tipo = chave;
    var botoes = $('chips-lanc').querySelectorAll('button');
    for (var i = 0; i < botoes.length; i++) {
      botoes[i].setAttribute('aria-checked', botoes[i].dataset.chave === chave ? 'true' : 'false');
    }
    var div = ehDividendo(chave), compra = ehCompra(chave), euaTipo = ehEua(chave), moedaTipo = euaTipo ? '(US$)' : '(R$)';
    $('lc-compra').hidden = div;
    $('lc-dividendo-box').hidden = !div;
    // Tipo e segmento só na compra; no administrador o dividendo ainda pede o segmento (a aba da planilha tem a coluna)
    $('lc-classe-rotulo').hidden = !compra;
    $('lc-segmento-rotulo').hidden = !compra && modoApp();
    $('lc-classe-linha').hidden = $('lc-classe-rotulo').hidden && $('lc-segmento-rotulo').hidden;
    $('lc-dolar-rotulo').hidden = !euaTipo || div;
    $('lc-moeda-preco').textContent = moedaTipo;
    $('lc-moeda-dividendo').textContent = moedaTipo;
    $('lc-moeda-imposto').textContent = moedaTipo;
    if (antes && antes !== familiaLanc()) {   // EUA <-> Brasil: tipo e segmento de um não servem no outro
      ['lc-classe', 'lc-segmento'].forEach(function (id) { $(id).value = ''; delete $(id).dataset.auto; });
    }
    atualizarListasLanc();
    preencherDoAtivo();
    if (euaTipo && !div) buscarDolarLanc();
    previaLanc();
  }

  // Refeito a cada abertura do formulário: os tipos dependem de quem está usando (planilha ou bot)
  function construirChipsLanc() {
    var box = $('chips-lanc');
    limpar(box);
    tiposLanc().forEach(function (t) {
      var b = h('button', '', t.rotulo);
      b.type = 'button';
      b.dataset.chave = t.chave;
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', 'false');
      b.addEventListener('click', function () { selecionarTipoLanc(t.chave); });
      box.appendChild(b);
    });
  }

  function limparFormLanc() {
    ['lc-ativo', 'lc-classe', 'lc-segmento', 'lc-preco', 'lc-qtd', 'lc-total', 'lc-dolar', 'lc-dividendo', 'lc-imposto']
      .forEach(function (id) { $(id).value = ''; delete $(id).dataset.auto; marcarInvalido($(id), false); });
    estado.lanc.totalManual = false; estado.lanc.dolarManual = false; estado.lanc.dolarDia = '';
    $('lc-data').value = dataLocal(new Date());
    $('lc-previa').textContent = '';
  }

  function fecharFormLanc() {
    $('form-lancamento').hidden = true;
    $('inv-novo').hidden = false;
  }

  $('inv-novo').addEventListener('click', function () {
    construirChipsLanc();
    limparFormLanc();
    $('form-lancamento').hidden = false;
    $('inv-novo').hidden = true;
    selecionarTipoLanc(estado.lanc.tipo || 'compra_eua');
    $('lc-ativo').focus();
  });
  $('lc-cancelar').addEventListener('click', fecharFormLanc);

  $('lc-ativo').addEventListener('input', function () { this.value = this.value.toUpperCase(); preencherDoAtivo(); previaLanc(); });
  $('lc-classe').addEventListener('input', function () { delete this.dataset.auto; this.value = this.value.toUpperCase(); });
  $('lc-segmento').addEventListener('input', function () { delete this.dataset.auto; });
  $('lc-data').addEventListener('change', function () { buscarDolarLanc(); previaLanc(); });
  ['lc-preco', 'lc-qtd'].forEach(function (id) {
    $(id).addEventListener('input', function () { recalcularTotalLanc(); previaLanc(); });
  });
  $('lc-total').addEventListener('input', function () { estado.lanc.totalManual = this.value.trim() !== ''; previaLanc(); });
  $('lc-dolar').addEventListener('input', function () {
    estado.lanc.dolarManual = this.value.trim() !== '';
    if (!estado.lanc.dolarManual) buscarDolarLanc();
    previaLanc();
  });
  ['lc-dividendo', 'lc-imposto'].forEach(function (id) { $(id).addEventListener('input', previaLanc); });

  // Último lançamento (o que o "Desfazer" desfaz) e os avisos que a gravação devolveu
  function mostrarUltimoLancamento(u) {
    $('inv-ultimo').hidden = !u;
    if (!u) return;
    $('inv-ultimo-resumo').textContent = u.resumo;
    var ul = $('inv-ultimo-avisos');
    limpar(ul);
    var av = estado.avisosLanc && estado.avisosLanc.id === u.id ? estado.avisosLanc.itens : [];
    av.forEach(function (a) { ul.appendChild(h('li', '', '⚠️ ' + a)); });
  }

  $('form-lancamento').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var L = estado.lanc, tipo = L.tipo, div = ehDividendo(tipo), compra = ehCompra(tipo);
    if (!tipo) { toast('Escolha o tipo de lançamento.', true); return; }
    var corpo = { tipo: tipo, ativo: $('lc-ativo').value.trim(), data: $('lc-data').value };
    var erro = null, erroEl = null;
    function exigir(el, ok, msg) { marcarInvalido(el, !ok); if (!ok && !erro) { erro = msg; erroEl = el; } }
    exigir($('lc-ativo'), !!corpo.ativo, 'Informe o ativo.');
    if (compra) {
      corpo.classe = $('lc-classe').value.trim();
      exigir($('lc-classe'), !!corpo.classe, 'Informe o tipo do ativo.');
    }
    if (compra || !modoApp()) {   // no bot só a compra tem segmento; na planilha o dividendo também
      corpo.segmento = $('lc-segmento').value.trim();
      exigir($('lc-segmento'), !!corpo.segmento, 'Informe o segmento.');
    }
    exigir($('lc-data'), !!corpo.data, 'Informe a data.');
    if (div) {
      corpo.dividendo = parseNumero($('lc-dividendo').value);
      corpo.imposto = parseNumero($('lc-imposto').value || '0', true);
      exigir($('lc-dividendo'), corpo.dividendo !== null, 'Informe o ' + (ehEua(tipo) ? 'dividendo' : 'provento') + ' no formato 2,95.');
      exigir($('lc-imposto'), corpo.imposto !== null, 'Imposto inválido (use 0 se não houve).');
    } else {
      corpo.preco = parseNumero($('lc-preco').value);
      corpo.qtd = parseNumero($('lc-qtd').value);
      exigir($('lc-preco'), corpo.preco !== null, 'Informe o preço.');
      exigir($('lc-qtd'), corpo.qtd !== null, 'Informe a quantidade.');
      if ($('lc-total').value.trim()) {
        corpo.total = parseNumero($('lc-total').value);
        exigir($('lc-total'), corpo.total !== null, 'Total inválido.');
      }
      if (ehEua(tipo) && $('lc-dolar').value.trim()) {
        corpo.dolar = parseNumero($('lc-dolar').value);
        exigir($('lc-dolar'), corpo.dolar !== null, 'Dólar inválido.');
      }
    }
    if (erro) { toast(erro, true); erroEl.focus(); return; }
    var botao = ev.submitter || this.querySelector('button[type=submit]'), rotulo = botao.textContent;
    botao.textContent = modoApp() ? 'Salvando…' : 'Gravando na planilha…';
    enviar(botao, api('POST', rotaInv('/lancar'), corpo)).then(function (r) {
      botao.textContent = rotulo;
      var u = r.investimentos.ultimo_lancamento;
      estado.avisosLanc = u ? { id: u.id, itens: r.avisos || [] } : null;
      fecharFormLanc();
      desenharInvestimentos(r.investimentos);
      if (historicoEmUso()) carregarHistorico();
      // no bot não há bloco "Último lançamento": os avisos (ex.: dólar de outro dia) vão junto do aviso de sucesso
      toast(modoApp() ? ['Lançado.'].concat(r.avisos || []).join(' ') : 'Lançado na planilha.', false);
    }).catch(function (e) { botao.textContent = rotulo; falha(e); });
  });

  $('inv-desfazer').addEventListener('click', function () {
    var u = (estado.inv || {}).ultimo_lancamento;
    if (!u) return;
    confirmar('Desfazer: ' + u.resumo + '?', function () {
      enviar($('inv-desfazer'), api('POST', '/api/admin/investimentos/desfazer', {})).then(function (r) {
        estado.avisosLanc = null;
        desenharInvestimentos(r.investimentos);
        if (historicoEmUso()) carregarHistorico();
        toast('Lançamento desfeito.', false);
      }).catch(falha);
    });
  });

  // ── Histórico (admin): compras, vendas e dividendos lidos da planilha, com filtros ──────────
  // O servidor manda todos os registros (algumas centenas); tipo, mercado, papel e período filtram aqui.
  var TIPOS_HIST = [
    { chave: 'todos', rotulo: 'Todos' }, { chave: 'compra', rotulo: 'Compras' },
    { chave: 'venda', rotulo: 'Vendas' }, { chave: 'dividendo', rotulo: 'Dividendos' }
  ];
  var MERCADOS_HIST = [
    { chave: 'todos', rotulo: 'Todos' }, { chave: 'EUA', rotulo: 'EUA' }, { chave: 'BR', rotulo: 'Brasil' }
  ];
  var ROTULO_TIPO_HIST = { compra: 'Compra', venda: 'Venda', dividendo: 'Dividendo' };
  var PASSO_HIST = 40;
  estado.hist = {
    linhas: null, atualizado: '', tipo: 'todos', mercado: 'todos', ativo: '', extra: '',
    periodo: 'tudo', de: '', ate: '', limite: PASSO_HIST, req: 0
  };

  // 8 casas no máximo, sem zeros sobrando: 4,80738285 / 2 / 0,5
  function enxuto(v, casas) { return Number(v).toLocaleString('pt-BR', { maximumFractionDigits: casas }); }
  function comSinal(v, fmt) { return (v > 0 ? '+' : v < 0 ? '−' : '') + fmt(Math.abs(v)); }

  // Linhas coloridas de uma venda: o resultado e, se o papel pagou dividendos, o resultado com eles
  function resultadoVenda(info, antes, resultado, dividendos, fmt) {
    // espaço não separável: na tela estreita a palavra não se solta do valor
    function frase(v) { return (v < 0 ? 'prejuízo ' : 'lucro ') + fmt(Math.abs(v)); }
    function linha(v, texto) { info.appendChild(h('span', 'sub ' + (v < 0 ? 'neg' : 'pos'), texto)); }
    linha(resultado, antes + frase(resultado));
    if (!dividendos) return;
    var final = Math.round((resultado + dividendos) * 100) / 100;
    linha(final, 'com ' + fmt(dividendos) + ' de dividendos: ' + frase(final));
  }

  function marcarChipsHist() {
    [['hi-chips-tipo', 'tipo'], ['hi-chips-mercado', 'mercado']].forEach(function (par) {
      var bs = $(par[0]).querySelectorAll('button');
      for (var i = 0; i < bs.length; i++) {
        bs[i].setAttribute('aria-checked', bs[i].dataset.chave === estado.hist[par[1]] ? 'true' : 'false');
      }
    });
  }

  function construirChipsHist(idBox, opcoes, campo) {
    var box = $(idBox);
    limpar(box);
    opcoes.forEach(function (o) {
      var b = h('button', '', o.rotulo);
      b.type = 'button';
      b.dataset.chave = o.chave;
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', 'false');
      b.addEventListener('click', function () {
        var H = estado.hist;
        H[campo] = o.chave; H.extra = ''; H.limite = PASSO_HIST;
        if (campo === 'mercado') preencherAtivosHist();
        marcarChipsHist();
        desenharHistorico();
      });
      box.appendChild(b);
    });
  }
  construirChipsHist('hi-chips-tipo', TIPOS_HIST, 'tipo');
  construirChipsHist('hi-chips-mercado', MERCADOS_HIST, 'mercado');

  function opcaoSelect(valor, rotulo) {
    var o = document.createElement('option');
    o.value = valor;
    o.textContent = rotulo;
    return o;
  }

  // Papéis que aparecem no histórico do mercado escolhido; `extra` entra mesmo sem movimento (papel
  // aberto pelo portfólio). Se o papel escolhido não existe mais na lista, volta para "Todos".
  function preencherAtivosHist(extra) {
    var H = estado.hist, sel = $('hi-ativo'), vistos = {}, lista = [];
    (H.linhas || []).forEach(function (r) {
      if (H.mercado !== 'todos' && r.mercado !== H.mercado) return;
      if (!vistos[r.ativo]) { vistos[r.ativo] = true; lista.push(r.ativo); }
    });
    if (extra && !vistos[extra]) { vistos[extra] = true; lista.push(extra); }
    lista.sort();
    if (H.ativo && !vistos[H.ativo]) H.ativo = '';
    limpar(sel);
    sel.appendChild(opcaoSelect('', 'Todos'));
    lista.forEach(function (a) { sel.appendChild(opcaoSelect(a, a)); });
    sel.value = H.ativo;
  }

  function preencherPeriodosHist() {
    var H = estado.hist, sel = $('hi-periodo'), anos = {}, lista = [];
    (H.linhas || []).forEach(function (r) {
      var a = r.data ? r.data.slice(0, 4) : '';
      if (a && !anos[a]) { anos[a] = true; lista.push(a); }
    });
    lista.sort().reverse();
    limpar(sel);
    sel.appendChild(opcaoSelect('tudo', 'Tudo'));
    sel.appendChild(opcaoSelect('mes', 'Este mês'));
    sel.appendChild(opcaoSelect('90d', 'Últimos 90 dias'));
    lista.forEach(function (a) { sel.appendChild(opcaoSelect(a, 'Ano ' + a)); });
    sel.appendChild(opcaoSelect('custom', 'Escolher datas…'));
    if (!Array.prototype.some.call(sel.options, function (o) { return o.value === H.periodo; })) H.periodo = 'tudo';
    sel.value = H.periodo;
  }

  // Limites do período em ISO (comparação de texto serve); '' = sem limite
  function intervaloHist() {
    var H = estado.hist, hoje = new Date(), iso = dataLocal(hoje);
    if (H.periodo === 'mes') return { de: iso.slice(0, 8) + '01', ate: '' };
    if (H.periodo === '90d') {
      return { de: dataLocal(new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate() - 90)), ate: '' };
    }
    if (/^\d{4}$/.test(H.periodo)) return { de: H.periodo + '-01-01', ate: H.periodo + '-12-31' };
    if (H.periodo === 'custom') return { de: H.de, ate: H.ate };
    return { de: '', ate: '' };
  }

  function filtrarHist() {
    var H = estado.hist, iv = intervaloHist();
    return (H.linhas || []).filter(function (r) {
      if (H.tipo !== 'todos' && r.tipo !== H.tipo) return false;
      if (H.mercado !== 'todos' && r.mercado !== H.mercado) return false;
      if (H.ativo && r.ativo !== H.ativo) return false;
      if (iv.de || iv.ate) {
        if (!r.data) return false;
        if (iv.de && r.data < iv.de) return false;
        if (iv.ate && r.data > iv.ate) return false;
      }
      return true;
    });
  }

  function linhaHist(r) {
    var fmt = r.mercado === 'BR' ? moeda : dolar;
    var li = h('li'), info = h('span', 'info'), cat = h('span', 'cat', r.ativo);
    var rotulo = ROTULO_TIPO_HIST[r.tipo] + (r.tipo === 'dividendo' ? '' : ' ' + (r.mercado === 'BR' ? 'Brasil' : 'EUA'));
    cat.appendChild(h('span', 'marca ' + r.tipo, rotulo));
    info.appendChild(cat);
    var quando = r.data ? dataBr(r.data) : 'sem data';
    if (r.tipo === 'dividendo') {
      info.appendChild(h('span', 'sub', quando + (r.segmento ? ' · ' + r.segmento : '')));
      info.appendChild(h('span', 'sub', 'imposto ' + fmt(r.imposto) + ' · líquido ' + fmt(Math.max(r.dividendo - r.imposto, 0))));
      li.appendChild(info);
      li.appendChild(h('span', 'val', fmt(r.dividendo)));
      botaoExcluirHist(li, r, fmt);
      return li;
    }
    info.appendChild(h('span', 'sub', quando + ' · ' + enxuto(r.qtd, 8) + ' un. × ' + fmt(r.preco)));
    if (r.tipo === 'compra' && r.dolar) {
      info.appendChild(h('span', 'sub', 'dólar R$ ' + numeroBr(r.dolar, 4) + ' · ≈ ' + moeda(r.total_brl)));
    } else if (r.tipo === 'venda') {
      if (r.so_custo) info.appendChild(h('span', 'sub', 'valor ao preço médio (sem o detalhe da venda)'));
      else resultadoVenda(info, 'custo ' + fmt(r.custo) + ' · ', r.resultado, r.dividendos, fmt);
    }
    li.appendChild(info);
    li.appendChild(h('span', 'val', fmt(r.total)));
    botaoExcluirHist(li, r, fmt);
    return li;
  }

  // Só no bot (quem tem `id`): corrige um lançamento errado. O servidor recusa a exclusão que deixaria
  // uma venda sem papéis suficientes e explica o motivo.
  function botaoExcluirHist(li, r, fmt) {
    if (!modoApp() || !r.id) return;
    var del = h('button', 'excluir', '🗑');
    del.type = 'button';
    var nome = ROTULO_TIPO_HIST[r.tipo].toLowerCase() + ' de ' + r.ativo + ' em ' + dataBr(r.data);
    del.setAttribute('aria-label', 'Excluir ' + nome);
    del.addEventListener('click', function () {
      confirmar('Excluir ' + nome + ' (' + fmt(r.tipo === 'dividendo' ? r.dividendo : r.total) + ')? Não dá para desfazer.', function () {
        enviar(del, api('DELETE', '/api/inv/' + r.id)).then(function (res) {
          desenharInvestimentos(res.investimentos);
          carregarHistorico();
          toast('Lançamento excluído.', false);
        }).catch(falha);
      });
    });
    li.appendChild(del);
  }

  function linhaResumoHist(a, fmt) {
    var nome = { compra: 'Comprado', venda: 'Vendido', dividendo: 'Dividendos recebidos' }[a.tipo];
    var li = h('li'), info = h('span', 'info'), partes = [];
    info.appendChild(h('span', 'cat', nome + ' · ' + (a.mercado === 'BR' ? 'Brasil' : 'EUA')));
    if (a.tipo === 'dividendo') {
      partes.push(a.n + (a.n === 1 ? ' pagamento' : ' pagamentos'));
      partes.push('imposto ' + fmt(a.imposto));
      partes.push('líquido ' + fmt(Math.max(a.total - a.imposto, 0)));
    } else {
      partes.push(a.n + (a.tipo === 'compra' ? (a.n === 1 ? ' compra' : ' compras') : (a.n === 1 ? ' venda' : ' vendas')));
      if (estado.hist.ativo) {   // somar unidades de papéis diferentes não quer dizer nada: só com um papel escolhido
        partes.push(enxuto(a.qtd, 8) + ' un.');
        if (a.tipo === 'compra' && a.qtd > 0) partes.push('preço médio ' + fmt(a.total / a.qtd));
      }
      if (a.tipo === 'compra' && a.mercado === 'EUA' && a.brl > 0) partes.push('≈ ' + moeda(a.brl));
    }
    info.appendChild(h('span', 'sub', partes.join(' · ')));
    if (a.tipo === 'venda' && !a.semResultado) resultadoVenda(info, '', a.resultado, a.dividendos, fmt);
    li.appendChild(info);
    li.appendChild(h('span', 'val', fmt(a.total)));
    return li;
  }

  // Totais do que está filtrado, uma linha por mercado e tipo (moedas diferentes não se misturam)
  function resumoHist(linhas) {
    var ul = $('hi-resumo'), agg = {};
    limpar(ul);
    linhas.forEach(function (r) {
      var k = r.mercado + '|' + r.tipo;
      var a = agg[k] || (agg[k] = { mercado: r.mercado, tipo: r.tipo, n: 0, qtd: 0, total: 0, brl: 0, imposto: 0, resultado: 0, dividendos: 0, semResultado: 0 });
      a.n++;
      if (r.tipo === 'dividendo') { a.total += r.dividendo; a.imposto += r.imposto; return; }
      a.qtd += r.qtd; a.total += r.total; a.brl += r.total_brl || 0;
      if (r.tipo === 'venda') {
        if (r.so_custo) a.semResultado++;
        else { a.resultado += r.resultado; a.dividendos += r.dividendos || 0; }
      }
    });
    ['compra', 'venda', 'dividendo'].forEach(function (tipo) {
      ['EUA', 'BR'].forEach(function (m) {
        if (agg[m + '|' + tipo]) ul.appendChild(linhaResumoHist(agg[m + '|' + tipo], m === 'BR' ? moeda : dolar));
      });
    });
    ul.hidden = !ul.firstChild;
  }

  function desenharHistorico() {
    var H = estado.hist, lista = $('hi-lista'), msg = $('hi-estado');
    limpar(lista);
    limpar($('hi-resumo'));
    $('hi-datas').hidden = H.periodo !== 'custom';
    if (!H.linhas) return;
    var linhas = filtrarHist();
    resumoHist(linhas);
    if (!linhas.length) {
      msg.textContent = modoApp() && !H.linhas.length ? 'Nenhum lançamento ainda. Toque em "Novo lançamento".' : 'Nenhum movimento com esses filtros.';
      $('hi-mais').hidden = true;
      return;
    }
    msg.textContent = linhas.length + (linhas.length === 1 ? ' movimento' : ' movimentos') +
      (H.atualizado && !modoApp() ? ' · lido da planilha em ' + new Date(H.atualizado).toLocaleString('pt-BR') : '');
    linhas.slice(0, H.limite).forEach(function (r) { lista.appendChild(linhaHist(r)); });
    var resta = linhas.length - H.limite;
    $('hi-mais').hidden = resta <= 0;
    if (resta > 0) $('hi-mais').textContent = 'Mostrar mais (' + resta + ' restantes)';
  }

  // O histórico serve a dois painéis: a lista (com filtros) e os gráficos de dividendos e aportes.
  function historicoEmUso() { return !$('inv-historico').hidden || (!$('inv-graficos').hidden && grafPrecisaHistorico()); }

  function textoLendoHistorico() { return modoApp() ? 'Carregando o histórico…' : 'Lendo o histórico na planilha…'; }

  function carregarHistorico() {
    var H = estado.hist, id = ++H.req;
    if (!H.linhas) {
      $('hi-estado').textContent = textoLendoHistorico();
      if (grafPrecisaHistorico()) $('gr-estado').textContent = textoLendoHistorico();
    }
    api('GET', rotaInv('/historico')).then(function (r) {
      if (id !== H.req) return;   // chegou uma resposta mais nova
      H.linhas = r.linhas || [];
      H.atualizado = r.atualizado_em || '';
      preencherPeriodosHist();
      preencherAtivosHist(H.extra);
      desenharHistorico();
      if (!$('inv-graficos').hidden) desenharGraficos();
    }).catch(function (e) {
      if (id !== H.req) return;
      if (!H.linhas) {
        var msg = (e && e.message) || 'Não consegui ler o histórico.';
        $('hi-estado').textContent = msg;
        if (grafPrecisaHistorico()) $('gr-estado').textContent = msg;
      } else falha(e);
    });
  }

  function abrirHistorico(filtro) {
    var H = estado.hist;
    if (filtro) {   // veio de um papel do portfólio: só ele, em todo o período
      H.tipo = 'todos'; H.mercado = filtro.mercado; H.ativo = filtro.ativo; H.extra = filtro.ativo; H.periodo = 'tudo';
    }
    H.limite = PASSO_HIST;
    $('inv-historico').hidden = false;
    $('inv-historico-abrir').hidden = true;
    marcarChipsHist();
    if (H.linhas) { preencherPeriodosHist(); preencherAtivosHist(H.extra); desenharHistorico(); }
    carregarHistorico();
    $('inv-historico').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function fecharHistorico() {
    $('inv-historico').hidden = true;
    $('inv-historico-abrir').hidden = false;
  }

  $('inv-historico-abrir').addEventListener('click', function () { abrirHistorico(null); });
  $('hi-fechar').addEventListener('click', fecharHistorico);
  $('hi-ativo').addEventListener('change', function () {
    estado.hist.ativo = this.value; estado.hist.extra = ''; estado.hist.limite = PASSO_HIST; desenharHistorico();
  });
  $('hi-periodo').addEventListener('change', function () {
    estado.hist.periodo = this.value; estado.hist.limite = PASSO_HIST; desenharHistorico();
  });
  $('hi-de').addEventListener('change', function () { estado.hist.de = this.value; estado.hist.limite = PASSO_HIST; desenharHistorico(); });
  $('hi-ate').addEventListener('change', function () { estado.hist.ate = this.value; estado.hist.limite = PASSO_HIST; desenharHistorico(); });
  $('hi-mais').addEventListener('click', function () { estado.hist.limite += PASSO_HIST; desenharHistorico(); });

  // ── Gráficos (admin): os mesmos da planilha, desenhados aqui ───────────────
  // Segmentos e "Por papel" saem do portfólio que já está na tela; Dividendos e Aportes, do histórico.
  var ABAS_GRAF = [
    { chave: 'segmentos', rotulo: 'Segmentos' }, { chave: 'papeis', rotulo: 'Por papel' },
    { chave: 'dividendos', rotulo: 'Dividendos' }, { chave: 'aportes', rotulo: 'Aportes' }
  ];
  var PALETA_GRAF = ['#3b82f6', '#f59e0b', '#10b981', '#a855f7', '#ef4444', '#06b6d4',
    '#ec4899', '#84cc16', '#f97316', '#6366f1', '#14b8a6', '#94a3b8'];
  var MESES_CURTOS = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
  estado.graf = { aba: 'segmentos' };

  function grafPrecisaHistorico() { return estado.graf.aba === 'dividendos' || estado.graf.aba === 'aportes'; }

  // Soma `valor(it)` por `chave(it)` e ordena do maior para o menor: [{nome, valor}]. Ignora o que não é positivo.
  function somarPor(itens, chave, valor) {
    var soma = Object.create(null), nomes = [];
    itens.forEach(function (it) {
      var k = chave(it), v = valor(it);
      if (!(v > 0)) return;
      if (!(k in soma)) { soma[k] = 0; nomes.push(k); }
      soma[k] += v;
    });
    return nomes.map(function (k) { return { nome: k, valor: soma[k] }; })
      .sort(function (a, b) { return b.valor - a.valor; });
  }

  function tituloGraf(box, texto) { box.appendChild(h('h3', 'gr-titulo', texto)); }

  function roscaGraf(box, titulo, fatias, formatar) {
    tituloGraf(box, titulo);
    var total = 0;
    fatias.forEach(function (f) { total += f.valor; });
    if (!(total > 0)) { box.appendChild(h('p', 'vazio', 'Sem dados.')); return; }

    var corpo = h('div', 'categorias');
    var R = 40, C = 2 * Math.PI * R, acumulado = 0;
    var svg = s('svg', { viewBox: '0 0 100 100', role: 'img', 'aria-label': titulo });
    svg.appendChild(s('circle', { cx: 50, cy: 50, r: R, fill: 'none', stroke: 'currentColor', 'stroke-opacity': '.08', 'stroke-width': 16 }));
    fatias.forEach(function (f, i) {
      var fatia = f.valor / total * C;
      svg.appendChild(s('circle', {
        cx: 50, cy: 50, r: R, fill: 'none', stroke: PALETA_GRAF[i % PALETA_GRAF.length], 'stroke-width': 16,
        'stroke-dasharray': fatia + ' ' + (C - fatia), 'stroke-dashoffset': -acumulado,
        transform: 'rotate(-90 50 50)'
      }));
      acumulado += fatia;
    });
    corpo.appendChild(svg);

    var ul = h('ul', 'legenda');
    fatias.forEach(function (f, i) {
      var li = h('li'), ponto = h('span', 'ponto');
      ponto.style.background = PALETA_GRAF[i % PALETA_GRAF.length];
      li.appendChild(ponto);
      li.appendChild(h('span', 'nome', f.nome));
      li.appendChild(h('span', 'pct', (f.valor / total * 100).toFixed(0) + '%'));
      li.appendChild(h('span', 'valor', formatar(f.valor)));
      ul.appendChild(li);
    });
    corpo.appendChild(ul);
    box.appendChild(corpo);
  }

  // Barras horizontais: o nome à esquerda, o valor à direita (cabem nomes de papéis no celular)
  function rankingGraf(box, titulo, itens, formatar) {
    tituloGraf(box, titulo);
    if (!itens.length) { box.appendChild(h('p', 'vazio', 'Sem dados.')); return; }
    var max = 0;
    itens.forEach(function (it) { if (it.valor > max) max = it.valor; });
    var ul = h('ul', 'rank');
    itens.forEach(function (it) {
      var li = h('li'), trilho = h('span', 'trilho'), enche = h('span', 'enche');
      enche.style.width = (it.valor / max * 100).toFixed(1) + '%';
      trilho.appendChild(enche);
      li.appendChild(h('span', 'nome', it.nome));
      li.appendChild(trilho);
      li.appendChild(h('span', 'valor', formatar(it.valor)));
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }

  // Barras ao longo do tempo (anos, meses): começa mostrando a mais recente; tocar numa barra mostra a dela
  function barrasTempoGraf(box, titulo, itens, larguraMax, resumo) {
    tituloGraf(box, titulo);
    var g = h('div', 'grafico'), leitura = h('p', 'leitura');
    box.appendChild(g);
    box.appendChild(leitura);
    leitura.textContent = itens[itens.length - 1].descricao;
    graficoBarras(g, leitura, itens, titulo, larguraMax);
    box.appendChild(h('p', 'sub-texto', (resumo ? resumo + ' ' : '') + 'Toque numa barra para ver cada valor.'));
  }

  // Um bloco por mercado que tenha pagamentos (moedas diferentes não se misturam)
  function graficoDividendos(box) {
    var todos = (estado.hist.linhas || []).filter(function (r) { return r.tipo === 'dividendo' && r.data; });
    if (!todos.length) { box.appendChild(h('p', 'vazio', 'Nenhum dividendo lançado.')); return; }
    [['EUA', dolar, 'Dividendos', 'EUA (US$)'], ['BR', moeda, 'Proventos', 'Brasil (R$)']].forEach(function (m) {
      var divs = todos.filter(function (r) { return r.mercado === m[0]; });
      if (divs.length) graficoDividendosMercado(box, divs, m[1], m[2], m[3]);
    });
  }

  function graficoDividendosMercado(box, divs, fmt, nome, local) {
    var porAno = {}, pagos = {}, total = 0, primeiro = 9999, ultimo = 0;
    divs.forEach(function (r) {
      var a = Number(r.data.slice(0, 4));
      porAno[a] = (porAno[a] || 0) + r.dividendo;
      pagos[a] = (pagos[a] || 0) + 1;
      total += r.dividendo;
      if (a < primeiro) primeiro = a;
      if (a > ultimo) ultimo = a;
    });
    var anos = [];   // do primeiro ao último ano com pagamento; um ano no meio sem pagamento fica zerado
    for (var a = primeiro; a <= ultimo; a++) {
      var v = porAno[a] || 0, n = pagos[a] || 0;
      anos.push({
        rotulo: String(a), valor: v, destaque: a === ultimo, mostrarRotulo: true,
        descricao: a + ': ' + fmt(v) + (n ? ' em ' + n + (n === 1 ? ' pagamento' : ' pagamentos') : ' (sem pagamentos)')
      });
    }
    barrasTempoGraf(box, nome + ' por ano · ' + local, anos, 36,
      'Total: ' + fmt(total) + ' em ' + divs.length + (divs.length === 1 ? ' pagamento.' : ' pagamentos.'));
    rankingGraf(box, nome + ' por papel · ' + local,
      somarPor(divs, function (r) { return r.ativo; }, function (r) { return r.dividendo; }), fmt);
  }

  // Aporte em reais: compra no Brasil como está; compra nos EUA pelo dólar do dia em que foi feita
  function aporteEmReais(r) {
    if (r.mercado === 'BR') return r.total;
    return r.total_brl > 0 ? r.total_brl : r.total * (r.dolar || 0);
  }

  function graficoAportes(box) {
    var meses = [], indice = Object.create(null), agora = new Date(), total = 0;
    for (var i = 11; i >= 0; i--) {   // os últimos 12 meses, o atual por último
      var d = new Date(agora.getFullYear(), agora.getMonth() - i, 1);
      indice[dataLocal(d).slice(0, 7)] = meses.length;
      meses.push({ mes: d.getMonth(), ano: d.getFullYear(), eua: 0, br: 0 });
    }
    (estado.hist.linhas || []).forEach(function (r) {
      if (r.tipo !== 'compra' || !r.data) return;
      var pos = indice[r.data.slice(0, 7)];
      if (pos === undefined) return;
      if (r.mercado === 'BR') meses[pos].br += aporteEmReais(r); else meses[pos].eua += aporteEmReais(r);
    });
    var itens = meses.map(function (m) {
      var v = m.eua + m.br;
      total += v;
      return {
        rotulo: MESES_CURTOS[m.mes], valor: v, destaque: v > 0, mostrarRotulo: true,
        descricao: MESES_CURTOS[m.mes] + '/' + m.ano + ': ' + (v > 0
          ? moeda(v) + ' (EUA ≈ ' + moeda(m.eua) + ' · Brasil ' + moeda(m.br) + ')' : 'sem aportes')
      };
    });
    if (!(total > 0)) { box.appendChild(h('p', 'vazio', 'Nenhuma compra nos últimos 12 meses.')); return; }
    barrasTempoGraf(box, 'Aportes por mês (R$) · últimos 12 meses', itens, null,
      'Total: ' + moeda(total) + ' (média de ' + moeda(total / 12) + ' por mês). Compras nos EUA em reais pelo dólar do dia.');
  }

  function desenharGraficos() {
    var G = estado.graf, box = $('gr-conteudo'), msg = $('gr-estado'), d = estado.inv || {};
    function porSegmento(it) { return it.segmento || 'Sem segmento'; }
    function porPapel(it) { return it.ativo; }
    function investido(it) { return it.total; }
    limpar(box);
    msg.textContent = '';
    if (G.aba === 'segmentos') {
      roscaGraf(box, 'Por segmento · EUA (US$)', somarPor(d.portfolio_eua || [], porSegmento, investido), dolar);
      roscaGraf(box, 'Por segmento · Brasil (R$)', somarPor(d.portfolio_brasil || [], porSegmento, investido), moeda);
    } else if (G.aba === 'papeis') {
      rankingGraf(box, 'Valor investido por papel · EUA (US$)', somarPor(d.portfolio_eua || [], porPapel, investido), dolar);
      rankingGraf(box, 'Valor investido por papel · Brasil (R$)', somarPor(d.portfolio_brasil || [], porPapel, investido), moeda);
    } else if (!estado.hist.linhas) {
      msg.textContent = textoLendoHistorico();
    } else if (G.aba === 'dividendos') {
      graficoDividendos(box);
    } else {
      graficoAportes(box);
    }
  }

  function marcarChipsGraf() {
    var bs = $('gr-chips').querySelectorAll('button');
    for (var i = 0; i < bs.length; i++) {
      bs[i].setAttribute('aria-checked', bs[i].dataset.chave === estado.graf.aba ? 'true' : 'false');
    }
  }

  ABAS_GRAF.forEach(function (o) {
    var b = h('button', '', o.rotulo);
    b.type = 'button';
    b.dataset.chave = o.chave;
    b.setAttribute('role', 'radio');
    b.setAttribute('aria-checked', 'false');
    b.addEventListener('click', function () {
      estado.graf.aba = o.chave;
      marcarChipsGraf();
      desenharGraficos();
      if (grafPrecisaHistorico()) carregarHistorico();
    });
    $('gr-chips').appendChild(b);
  });

  function abrirGraficos() {
    $('inv-graficos').hidden = false;
    $('inv-graficos-abrir').hidden = true;
    marcarChipsGraf();
    desenharGraficos();
    if (grafPrecisaHistorico()) carregarHistorico();
    $('inv-graficos').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function fecharGraficos() {
    $('inv-graficos').hidden = true;
    $('inv-graficos-abrir').hidden = false;
  }

  $('inv-graficos-abrir').addEventListener('click', abrirGraficos);
  $('gr-fechar').addEventListener('click', fecharGraficos);

  // ── Suporte (quem usa os investimentos só no bot): a mensagem chega ao administrador no Telegram ──
  var SUPORTE_MIN = 5;

  function fecharSuporte() {
    $('inv-suporte-form').hidden = true;
    $('inv-suporte-abrir').hidden = false;
  }
  function contarSuporte() { $('inv-suporte-contagem').textContent = $('inv-suporte-texto').value.length + '/500'; }

  $('inv-suporte-abrir').addEventListener('click', function () {
    $('inv-suporte-form').hidden = false;
    $('inv-suporte-abrir').hidden = true;
    contarSuporte();
    $('inv-suporte-texto').focus();
  });
  $('inv-suporte-cancelar').addEventListener('click', fecharSuporte);
  $('inv-suporte-texto').addEventListener('input', function () { marcarInvalido(this, false); contarSuporte(); });
  $('inv-suporte-form').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var campo = $('inv-suporte-texto'), texto = campo.value.trim();
    if (texto.length < SUPORTE_MIN) {
      marcarInvalido(campo, true);
      toast('Escreva sua mensagem (pelo menos ' + SUPORTE_MIN + ' letras).', true);
      campo.focus();
      return;
    }
    var botao = ev.submitter || this.querySelector('button[type=submit]');
    enviar(botao, api('POST', '/api/suporte', { mensagem: texto })).then(function () {
      campo.value = '';
      fecharSuporte();
      toast('Mensagem enviada ao suporte. A resposta chega pelo Telegram.', false);
    }).catch(falha);   // a mensagem digitada fica na caixa se o envio falhar
  });

  // ── Agenda: a receber e contas fixas ───────────────────────────────────────
  var ROTULO_STATUS = { atrasada: 'Atrasada', hoje: 'Vence hoje', futura: 'Em dia', quitada: 'Quitada' };
  estado.sub = 'receber';
  estado.abertas = {};     // dívidas com a lista de parcelas aberta
  estado.dividas = null;

  function dataBr(iso) { return iso.slice(8, 10) + '/' + iso.slice(5, 7) + '/' + iso.slice(0, 4); }

  // Mesma regra do servidor: soma meses mantendo o dia (31/01 + 1 mês = 28/02 ou 29/02)
  function somarMeses(iso, n) {
    var a = +iso.slice(0, 4), m = +iso.slice(5, 7) - 1, d = +iso.slice(8, 10);
    var idx = m + n, ano = a + Math.floor(idx / 12), mes = ((idx % 12) + 12) % 12;
    var dia = Math.min(d, new Date(ano, mes + 1, 0).getDate());
    return ano + '-' + (mes + 1 < 10 ? '0' : '') + (mes + 1) + '-' + (dia < 10 ? '0' : '') + dia;
  }

  function carregarAgenda() {
    if (estado.sub === 'fixas') carregarFixas(); else carregarDividas();
  }

  document.querySelectorAll('.seg button').forEach(function (b) {
    b.addEventListener('click', function () {
      estado.sub = b.dataset.sub;
      document.querySelectorAll('.seg button').forEach(function (x) {
        x.setAttribute('aria-selected', x === b ? 'true' : 'false');
      });
      $('sub-receber').hidden = estado.sub !== 'receber';
      $('sub-fixas').hidden = estado.sub !== 'fixas';
      carregarAgenda();
    });
  });

  // ── A receber
  function carregarDividas() { api('GET', '/api/receber').then(desenharDividas).catch(falha); }

  // Diálogo "Somar ao saldo?": resultado true (soma), false (só marca) ou null (cancelou)
  var dialogoCb = null, focoAntes = null;
  function abrirDialogoRec(texto, cb) {
    dialogoCb = cb;
    focoAntes = document.activeElement;
    $('dialogo-txt').textContent = texto;
    $('dialogo-rec').hidden = false;
    $('rec-soma').focus();
  }
  function fecharDialogoRec(resultado) {
    $('dialogo-rec').hidden = true;
    var cb = dialogoCb;
    dialogoCb = null;
    try { if (focoAntes && focoAntes.focus) focoAntes.focus(); } catch (e) { /* elemento removido */ }
    if (cb && resultado !== null) cb(resultado);
  }
  $('rec-soma').addEventListener('click', function () { fecharDialogoRec(true); });
  $('rec-nao').addEventListener('click', function () { fecharDialogoRec(false); });
  $('rec-cancela').addEventListener('click', function () { fecharDialogoRec(null); });
  $('dialogo-rec').addEventListener('click', function (ev) { if (ev.target === this) fecharDialogoRec(null); });
  document.addEventListener('keydown', function (ev) {
    if ($('dialogo-rec').hidden) return;
    if (ev.key === 'Escape') { fecharDialogoRec(null); return; }
    if (ev.key === 'Tab') {   // mantém o foco dentro do diálogo
      var bs = [$('rec-soma'), $('rec-nao'), $('rec-cancela')];
      var i = bs.indexOf(document.activeElement);
      var prox = ev.shiftKey ? (i <= 0 ? bs.length - 1 : i - 1) : (i === bs.length - 1 ? 0 : i + 1);
      ev.preventDefault();
      bs[prox].focus();
    }
  });

  function desenharDividas(d) {
    estado.dividas = d;
    setSaldo(d.saldo);
    $('rc-aberto').textContent = moeda(d.em_aberto);
    $('rc-atrasado').textContent = moeda(d.atrasado);
    $('rc-atrasado').className = d.atrasado > 0 ? 'neg' : '';
    var box = $('lista-dividas');
    limpar(box);
    if (!d.dividas.length) {
      box.appendChild(h('p', 'vazio', 'Ninguém te deve nada por aqui. Toque em “+ Nova dívida” para anotar.'));
      return;
    }
    var ordem = d.dividas.slice().sort(function (a, b) {
      if ((a.status === 'quitada') !== (b.status === 'quitada')) return a.status === 'quitada' ? 1 : -1;
      return (a.proximo_vencimento || '9') < (b.proximo_vencimento || '9') ? -1 : 1;
    });
    ordem.forEach(function (dv) { box.appendChild(cartaoDivida(dv, d.hoje)); });
  }

  function cartaoDivida(dv, hojeIso) {
    var sec = h('section', 'bloco divida ' + dv.status);
    var topo = h('div', 'divida-topo');
    topo.appendChild(h('strong', '', dv.pessoa));
    topo.appendChild(h('span', 'selo ' + dv.status, ROTULO_STATUS[dv.status] || dv.status));
    sec.appendChild(topo);
    if (dv.descricao) sec.appendChild(h('p', 'sub-texto', dv.descricao));
    sec.appendChild(h('p', 'divida-info',
      'Recebido ' + dv.recebidas + '/' + dv.total_parcelas + ' · falta ' + moeda(dv.restante)));
    if (dv.proximo_vencimento) sec.appendChild(h('p', 'sub-texto', 'Próximo vencimento: ' + dataBr(dv.proximo_vencimento)));

    var aberta = !!estado.abertas[dv.id];
    var alternar = h('button', 'secundario', aberta ? 'Ocultar parcelas' : 'Ver parcelas (' + dv.total_parcelas + ')');
    alternar.type = 'button';
    alternar.addEventListener('click', function () {
      estado.abertas[dv.id] = !aberta;
      desenharDividas(estado.dividas);
    });
    sec.appendChild(alternar);

    if (aberta) {
      var ul = h('ul', 'lista');
      dv.parcelas.forEach(function (p) {
        var atrasada = !p.recebida && p.vencimento < hojeIso;
        var li = h('li', (p.recebida ? 'paga' : '') + (atrasada ? ' atrasada' : ''));
        li.appendChild(h('span', 'dia', p.numero + '/' + dv.total_parcelas));
        var info = h('span', 'info');
        info.appendChild(h('span', 'cat', moeda(p.valor)));
        info.appendChild(h('span', 'sub', p.recebida
          ? (p.somada ? 'Recebida · somada ao saldo' : 'Recebida · saldo não alterado')
          : (atrasada ? 'Venceu em ' : 'Vence em ') + dataBr(p.vencimento)));
        li.appendChild(info);
        var b = h('button', p.recebida ? 'desfazer' : 'rec', p.recebida ? 'Desfazer' : '✓ Recebi');
        b.type = 'button';
        b.setAttribute('aria-label', (p.recebida ? 'Desfazer recebimento da parcela ' : 'Marcar como recebida a parcela ') + p.numero);
        b.addEventListener('click', function () {
          if (p.recebida) {
            enviar(b, api('POST', '/api/receber/parcelas/' + p.id + '/desfazer', {})).then(function (r) {
              desenharDividas(r);
              estado.resumoDesatualizado = true;
              toast(p.somada ? 'Recebimento desfeito e o valor saiu do saldo.' : 'Recebimento desfeito.', false);
            }).catch(falha);
            return;
          }
          // A pessoa escolhe, a cada recebimento, se o valor soma no saldo
          abrirDialogoRec('Parcela ' + p.numero + '/' + dv.total_parcelas + ' de ' + dv.pessoa + ': ' + moeda(p.valor)
            + '. Somar esse valor ao seu saldo?', function (somar) {
            api('POST', '/api/receber/parcelas/' + p.id + '/receber', { somar_saldo: somar }).then(function (r) {
              desenharDividas(r);
              estado.resumoDesatualizado = true;
              toast(somar ? 'Recebido e somado ao saldo: ' + moeda(r.saldo) : 'Marcado como recebido (saldo não alterado).', false);
            }).catch(falha);
          });
        });
        li.appendChild(b);
        ul.appendChild(li);
      });
      sec.appendChild(ul);
    }

    var excluir = h('button', 'perigo', 'Excluir dívida');
    excluir.type = 'button';
    excluir.addEventListener('click', function () {
      confirmar('Excluir a dívida de ' + dv.pessoa + ' e todas as parcelas?', function () {
        api('DELETE', '/api/receber/' + dv.id).then(function (r) {
          delete estado.abertas[dv.id];
          desenharDividas(r);
          toast('Dívida excluída.', false);
        }).catch(falha);
      });
    });
    sec.appendChild(excluir);
    return sec;
  }

  function previaDivida() {
    var valor = parseValor($('dv-valor').value), n = parseInt($('dv-parcelas').value, 10), venc = $('dv-venc').value;
    var p = $('dv-previa');
    if (valor === null || !(n >= 1 && n <= 120) || !venc) { p.textContent = ''; return; }
    p.textContent = n + (n === 1 ? ' parcela' : ' parcelas') + ' de ' + moeda(valor) + ' = ' + moeda(Math.round(valor * n * 100) / 100)
      + ' · de ' + dataBr(venc) + (n > 1 ? ' até ' + dataBr(somarMeses(venc, n - 1)) : '');
  }
  ['dv-valor', 'dv-parcelas', 'dv-venc'].forEach(function (id) { $(id).addEventListener('input', previaDivida); });

  $('btn-nova-divida').addEventListener('click', function () {
    $('form-divida').hidden = false;
    $('btn-nova-divida').hidden = true;
    if (!$('dv-venc').value) $('dv-venc').value = dataLocal(new Date());
    previaDivida();
    $('dv-pessoa').focus();
  });
  $('dv-cancelar').addEventListener('click', function () {
    $('form-divida').hidden = true;
    $('btn-nova-divida').hidden = false;
  });
  $('form-divida').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var pessoa = $('dv-pessoa'), valorEl = $('dv-valor');
    var valor = parseValor(valorEl.value), n = parseInt($('dv-parcelas').value, 10), venc = $('dv-venc').value;
    marcarInvalido(pessoa, !pessoa.value.trim());
    marcarInvalido(valorEl, valor === null);
    if (!pessoa.value.trim()) { toast('Informe o nome da pessoa.', true); pessoa.focus(); return; }
    if (valor === null) { toast('Informe o valor da parcela no formato 200,00.', true); valorEl.focus(); return; }
    if (!(n >= 1 && n <= 120)) { toast('O número de parcelas deve ficar entre 1 e 120.', true); return; }
    if (!venc) { toast('Informe o primeiro vencimento.', true); return; }
    var corpo = { pessoa: pessoa.value, descricao: $('dv-desc').value, valor_parcela: valor, parcelas: n, primeiro_vencimento: venc };
    enviar(ev.submitter || this.querySelector('button[type=submit]'), api('POST', '/api/receber', corpo)).then(function (r) {
      pessoa.value = ''; $('dv-desc').value = ''; valorEl.value = ''; $('dv-parcelas').value = '1'; $('dv-previa').textContent = '';
      $('form-divida').hidden = true;
      $('btn-nova-divida').hidden = false;
      desenharDividas(r);
      toast('Dívida anotada. O bot avisa no dia de cada vencimento.', false);
    }).catch(falha);
  });

  // ── Contas fixas
  function carregarFixas() { api('GET', '/api/fixas').then(desenharFixas).catch(falha); }

  function desenharFixas(d) {
    var ativas = d.fixas.filter(function (f) { return f.ativa; }).length;
    $('fx-total').textContent = moeda(d.total_mensal);
    $('fx-qtd').textContent = String(ativas);
    var ul = $('lista-fixas');
    limpar(ul);
    if (!d.fixas.length) { ul.appendChild(h('li', 'vazio', 'Nenhuma conta fixa. Toque em “+ Nova conta fixa”.')); return; }
    d.fixas.forEach(function (f) {
      var li = h('li', f.ativa ? '' : 'pausada');
      li.appendChild(h('span', 'dia', 'dia ' + f.dia));
      var info = h('span', 'info');
      info.appendChild(h('span', 'cat', f.descricao));
      info.appendChild(h('span', 'sub', f.rotulo + (f.ativa ? ' · próximo: ' + dataBr(f.proximo) : ' · pausada')));
      li.appendChild(info);
      li.appendChild(h('span', 'val', moeda(f.valor)));
      var pausar = h('button', 'excluir', f.ativa ? '⏸' : '▶');
      pausar.type = 'button';
      pausar.setAttribute('aria-label', (f.ativa ? 'Pausar ' : 'Retomar ') + f.descricao);
      pausar.addEventListener('click', function () {
        api('POST', '/api/fixas/' + f.id + (f.ativa ? '/pausar' : '/retomar'), {}).then(desenharFixas).catch(falha);
      });
      var del = h('button', 'excluir', '🗑');
      del.type = 'button';
      del.setAttribute('aria-label', 'Excluir ' + f.descricao);
      del.addEventListener('click', function () {
        confirmar('Excluir a conta fixa “' + f.descricao + '”? Os gastos já lançados continuam.', function () {
          api('DELETE', '/api/fixas/' + f.id).then(function (r) { desenharFixas(r); toast('Conta fixa excluída.', false); }).catch(falha);
        });
      });
      var botoes = h('span', 'botoes');
      botoes.appendChild(pausar);
      botoes.appendChild(del);
      li.appendChild(botoes);
      ul.appendChild(li);
    });
  }

  $('btn-nova-fixa').addEventListener('click', function () {
    $('form-fixa').hidden = false;
    $('btn-nova-fixa').hidden = true;
    $('fx-desc').focus();
  });
  $('fx-cancelar').addEventListener('click', function () {
    $('form-fixa').hidden = true;
    $('btn-nova-fixa').hidden = false;
  });
  $('form-fixa').addEventListener('submit', function (ev) {
    ev.preventDefault();
    var desc = $('fx-desc'), valorEl = $('fx-valor'), diaEl = $('fx-dia');
    var valor = parseValor(valorEl.value), dia = parseInt(diaEl.value, 10);
    marcarInvalido(desc, !desc.value.trim());
    marcarInvalido(valorEl, valor === null);
    if (!desc.value.trim()) { toast('Informe a descrição da conta.', true); desc.focus(); return; }
    if (!estado.catFixa) { toast('Escolha uma categoria.', true); return; }
    if (valor === null) { toast('Informe o valor no formato 1200,00.', true); valorEl.focus(); return; }
    if (!(dia >= 1 && dia <= 31)) { toast('O dia do mês deve ficar entre 1 e 31.', true); diaEl.focus(); return; }
    var corpo = { descricao: desc.value, categoria: estado.catFixa, valor: valor, dia: dia };
    enviar(ev.submitter || this.querySelector('button[type=submit]'), api('POST', '/api/fixas', corpo)).then(function (r) {
      desc.value = ''; valorEl.value = '';
      $('form-fixa').hidden = true;
      $('btn-nova-fixa').hidden = false;
      desenharFixas(r);
      estado.resumoDesatualizado = true;
      toast('Conta fixa salva. Será lançada sozinha todo mês.', false);
    }).catch(falha);
  });

  iniciar();
})();
