/* Демо-данные и общие функции для макетов страницы психолога (psy-a..psy-d).
   Данные выдуманы, поля как в текущей таблице /s/ и /p/. */
var PSY = {
  owner: "Аня",
  from: "2026-11-21", to: "2026-12-20", until: "2026-12-27", views: 3,
  entries: [
    {d:"2026-12-20T21:10",place:"Дом",sit:"Перед сном прокручивала разговор с начальником",trig:"Критика",body:"грудь — сжатие, ком в горле",th:"Меня уволят, я всё испортила",emo:["Тревога","Стыд"],l0:8,l1:5,help:"Дыхание 4-7-8, записала мысли",needs:"Поддержка",note:"Помогло быстрее, чем обычно"},
    {d:"2026-12-20T09:40",place:"Метро",sit:"Давка, поезд встал в тоннеле",trig:"Толпа",body:"сердцебиение, жар",th:"Сейчас станет плохо и никто не поможет",emo:["Паника"],l0:9,l1:6,help:"Заземление 5-4-3-2-1",needs:"Безопасность",note:""},
    {d:"2026-12-18T14:00",place:"Работа",sit:"Выступление на планёрке",trig:"Оценка",body:"дрожь в руках",th:"Все заметят, что я волнуюсь",emo:["Тревога"],l0:6,l1:3,help:"Подготовила тезисы заранее",needs:"Признание",note:"Прошло нормально"},
    {d:"2026-12-16T22:30",place:"Дом",sit:"Не могла уснуть",trig:"Неопределённость",body:"напряжение в плечах",th:"Завтра будет ужасный день",emo:["Тревога","Усталость"],l0:5,l1:4,help:"Тёплый душ",needs:"Отдых",note:""},
    {d:"2026-12-15T11:20",place:"Врач",sit:"Ждала результаты анализов",trig:"Неопределённость",body:"тошнота",th:"Найдут что-то серьёзное",emo:["Страх"],l0:7,l1:2,help:"Позвонила маме",needs:"Поддержка",note:"Анализы в норме"},
    {d:"2026-12-13T18:00",place:"Магазин",sit:"Кассир нагрубил",trig:"Критика",body:"жар в лице",th:"Со мной что-то не так",emo:["Раздражение","Стыд"],l0:5,l1:2,help:"Прогулка",needs:"Уважение",note:""},
    {d:"2026-12-11T08:30",place:"Дом",sit:"Проспала будильник",trig:"Оценка",body:"сердцебиение",th:"Опять подведу всех",emo:["Тревога"],l0:7,l1:4,help:"Написала, что задержусь",needs:"Контроль",note:""},
    {d:"2026-12-08T20:15",place:"Дом",sit:"Ссора с партнёром",trig:"Критика",body:"ком в горле",th:"Он уйдёт",emo:["Страх","Грусть"],l0:8,l1:5,help:"Взяли паузу, потом поговорили",needs:"Близость",note:"Обсудить на сессии"},
    {d:"2026-12-05T13:00",place:"Работа",sit:"Дедлайн перенесли на раньше",trig:"Срочность",body:"напряжение в челюсти",th:"Не успею",emo:["Тревога"],l0:6,l1:4,help:"Разбила задачу на шаги",needs:"Контроль",note:""},
    {d:"2026-12-02T19:30",place:"Улица",sit:"Шла одна в темноте",trig:"Темнота",body:"холод в руках",th:"За мной кто-то идёт",emo:["Страх"],l0:6,l1:2,help:"Позвонила подруге",needs:"Безопасность",note:""},
    {d:"2026-11-28T10:00",place:"Работа",sit:"Звонок незнакомого номера",trig:"Неопределённость",body:"сердцебиение",th:"Что-то случилось",emo:["Тревога"],l0:5,l1:1,help:"Перезвонила — это была доставка",needs:"",note:""},
    {d:"2026-11-24T21:00",place:"Дом",sit:"Читала новости",trig:"Неопределённость",body:"тяжесть в груди",th:"Всё становится только хуже",emo:["Тревога","Бессилие"],l0:7,l1:5,help:"Выключила телефон",needs:"Покой",note:""}
  ],
  wins: ["Выступила на планёрке, хотя хотела отказаться","Сама позвонила врачу","Доехала на метро после паники"],
  moods: {"2026-12-20":3,"2026-12-19":2,"2026-12-18":4,"2026-12-17":4,"2026-12-16":3,"2026-12-14":4,"2026-12-12":5,"2026-12-10":3,"2026-12-09":4,"2026-12-07":2,"2026-12-04":4,"2026-12-01":3}
};
PSY.q = new URLSearchParams(location.search);
/* Темы «Поговорить потом»: не обсуждённые видны все, обсуждённые — только за период сводки (как в share.html и psy.html).
   ?tab=talk — вкладка открыта, ?talk=empty — тем нет, ?lang=uk — украинский. */
PSY.uk = PSY.q.get('lang') === 'uk';
PSY.talks = PSY.q.get('talk') === 'empty' ? [] : PSY.uk ? [
  {d:"2026-12-20T21:25",t:"Чому після розмов з керівником так довго не можу заспокоїтися"},
  {d:"2026-12-20T10:05",t:"Що робити, коли поїзд зупиняється в тунелі"},
  {d:"2026-12-14T19:00",t:"Як відмовляти без почуття провини"},
  {d:"2026-12-03T12:00",t:"Чи варто повертатися до ранкових прогулянок",done:"2026-12-12"}] : [
  {d:"2026-12-20T21:25",t:"Почему после разговоров с начальником так долго не могу успокоиться"},
  {d:"2026-12-20T10:05",t:"Что делать, когда поезд встаёт в тоннеле"},
  {d:"2026-12-14T19:00",t:"Как отказывать без чувства вины"},
  {d:"2026-12-03T12:00",t:"Стоит ли вернуться к утренним прогулкам",done:"2026-12-12"}];
PSY.talkN = PSY.talks.filter(function(x){return !x.done}).length;
PSY.talkHtml = function(){
  var li=function(x){return '<li class="tk'+(x.done?' done':'')+'"><p>'+PSY.esc(x.t)+'</p><small>'+PSY.dt(x.d)+(x.done?' · обсудили '+PSY.dt(x.done):'')+'</small></li>'};
  var w=PSY.talks.filter(function(x){return !x.done}), d=PSY.talks.filter(function(x){return x.done});
  if(!PSY.talks.length) return '<p class="tk0">Тем для разговора пока нет.</p>';
  return (w.length?'<ul class="tks">'+w.map(li).join('')+'</ul>':'')+(d.length?'<h3 class="tkh">Уже обсудили</h3><ul class="tks">'+d.map(li).join('')+'</ul>':'');
};
PSY.tabs = function(){return '<div class="tabs" role="tablist"><button type="button" role="tab" data-v="list">Записи ('+PSY.entries.length+')</button><button type="button" role="tab" data-v="talk">Поговорить ('+PSY.talkN+')</button></div>'};
PSY.tabsOn = function(){
  var set=function(v){document.querySelectorAll('[role=tab]').forEach(function(b){b.setAttribute('aria-selected',b.dataset.v===v)});
    document.querySelectorAll('[data-view]').forEach(function(x){x.hidden=x.dataset.view!==v})};
  document.querySelectorAll('[role=tab]').forEach(function(b){b.addEventListener('click',function(){set(b.dataset.v)})});
  set(PSY.q.get('tab')==='talk'?'talk':'list');
};
PSY.dark = (PSY.q.get('theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark';
document.documentElement.classList.toggle('dark', PSY.dark);
PSY.MON = PSY.uk ? ["січ","лют","бер","кві","тра","чер","лип","сер","вер","жов","лис","гру"] : ["янв","фев","мар","апр","мая","июн","июл","авг","сен","окт","ноя","дек"];
PSY.WD = ["вс","пн","вт","ср","чт","пт","сб"];
PSY.dt = function(s){var d=new Date(s);return d.getDate()+" "+PSY.MON[d.getMonth()]};
PSY.tm = function(s){return s.slice(11,16)};
PSY.wd = function(s){return PSY.WD[new Date(s).getDay()]};
PSY.lv = function(v){return v>=7?'hi':v>=4?'mid':'lo'};
PSY.esc = function(s){return String(s).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]})};
/* Записи по дням (новые сверху): каждый день — своя рамка, как в таблице share.html и psy.html */
PSY.days = function(es){var o=[],l=null;es.forEach(function(e){var k=e.d.slice(0,10);if(!l||l.k!==k){l={k:k,es:[]};o.push(l)}l.es.push(e)});return o};
PSY.count = function(key){var m={};PSY.entries.forEach(function(e){var v=e[key];(Array.isArray(v)?v:[v]).forEach(function(x){if(x)m[x]=(m[x]||0)+1})});
  return Object.keys(m).map(function(k){return [k,m[k]]}).sort(function(a,b){return b[1]-a[1]})};
PSY.avg = function(k){var s=0;PSY.entries.forEach(function(e){s+=e[k]});return (s/PSY.entries.length).toFixed(1).replace('.',',')};
/* Линия пика и итога по дням (старые слева) */
PSY.spark = function(w,h){
  var E=PSY.entries.slice().reverse(), n=E.length, px=function(i){return 14+i*(w-28)/(n-1)}, py=function(v){return h-12-v*(h-24)/10};
  var p0=E.map(function(e,i){return px(i)+','+py(e.l0)}).join(' '), p1=E.map(function(e,i){return px(i)+','+py(e.l1)}).join(' ');
  var g=''; [0,5,10].forEach(function(v){g+='<line x1="0" x2="'+w+'" y1="'+py(v)+'" y2="'+py(v)+'" class="gl"/><text x="2" y="'+(py(v)-3)+'" class="gt">'+v+'</text>'});
  var dots=E.map(function(e,i){return '<circle cx="'+px(i)+'" cy="'+py(e.l0)+'" r="3.5" class="d0"/><circle cx="'+px(i)+'" cy="'+py(e.l1)+'" r="3" class="d1"/>'}).join('');
  return '<svg viewBox="0 0 '+w+' '+h+'" role="img" aria-label="Уровень тревоги: пик и после"><g>'+g+'</g><polyline points="'+p0+'" class="l0"/><polyline points="'+p1+'" class="l1"/>'+dots+'</svg>';
};
