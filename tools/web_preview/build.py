"""Build the owner-only standalone review. All inputs are explicitly allow-listed."""
from pathlib import Path
import argparse, json, shutil, sys
from dataclasses import asdict
from bs4 import BeautifulSoup
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app.foundation.runtime_settings import parameter_specs
C=ROOT/'app/foundation/console'
P=Path(__file__).resolve().parent
def snippet(x): return BeautifulSoup(x,'html.parser')
def build(out):
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()): raise ValueError('Use a new empty output directory; no existing files are removed.')
    asset=out/'console';asset.mkdir();(asset/'vendor').mkdir()
    for name in ('console.css','operator.css','operator.js','phone.css','operator-settings.css','operator-settings.js','studio.css','studio.js','mishka-brand-banner.png','phone-model.js','button-cap.svg','vendor/three.core.min.js','vendor/three.module.min.js','vendor/LICENSE.three','vendor/golos-text.ttf','vendor/OFL-Golos-Text.txt'):
        shutil.copyfile(C/name,asset/name)
    shutil.copyfile(P/'sample-io.js',out/'sample-io.js');shutil.copyfile(P/'phone-review.js',out/'phone-review.js')
    params=[]
    for spec in parameter_specs():
        d=asdict(spec); d['type']={'integer':'int','number':'float'}[d['type']];params.append(d)
    (out/'sample-parameters.js').write_text('window.REVIEW_PARAMETER_SPECS='+json.dumps(params,ensure_ascii=False)+';\n')
    for src,dst in [('operator.html','index.html'),('index.html','phone.html')]:
        soup=BeautifulSoup((C/src).read_text(),'html.parser')
        # All public Site interactions are local, including the mock fetch responses. No secrets.
        csp=soup.new_tag('meta',attrs={'http-equiv':'Content-Security-Policy','content':"default-src 'self'; connect-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"});soup.head.insert(0,csp)
        for script in soup.select('script[src]'):
            if script['src'].split('?')[0] in ['/console/phone.js','/console/console.js']:script.decompose()
        for i,name in enumerate(('sample-parameters.js','sample-io.js'),1): soup.head.insert(i,soup.new_tag('script',src='/'+name))
        for a in soup.select('a[href]'):
            if a['href']=='/console/operator':a['href']='/index.html'
            elif a['href']=='/console':a['href']='/phone.html'
        for form in soup.select('.logout-form'):form.decompose()
        bar=snippet('<div class="review-bar"><span><strong>Демо</strong><span class="review-disconnect"> · без стенда</span></span><label for="review-scenario">Сценарий <select id="review-scenario"><option value="game">Игра в слова</option><option value="quiet">Тихий старт</option><option value="attention">Запрос помощи</option><option value="fault">Отключение устройства</option><option value="offline">Нет связи</option></select></label></div>')
        soup.select_one('.toolbar').append(bar);soup.title.string='Мишка · '+('Пульт оператора' if src=='operator.html' else 'Телефон')+' · Предпросмотр'
        if src=='operator.html':
            # Real renderer and filters consume synthetic snapshots and nothing else.
            soup.select_one('.operator-footer').clear();soup.select_one('.operator-footer').append('Вымышленный сеанс для проверки интерфейса. Записи ребёнка, персональные данные и связь со стендом не используются.')
            soup.select_one('#operator-venue-badge').string='Демонстрационная сессия';soup.select_one('#operator-venue-badge')['hidden']='hidden'
        else:
            soup.body.append(soup.new_tag('script',type='module',src='/phone-review.js'))
            for el in soup.select('.tester-guide,.phone-mic-indicator,#connection,#phone-open-tools,#phone-tools,.phone-shell,.device-actions,.input-panel,#phone-start,#phone-end,#phone-sound,#phone-microphone,#phone-skip-interview,#phone-media-status,#phone-availability,.phone-options'):el.decompose()
            soup.select_one('.phone-main-actions').append(snippet('<button id="review-quiet" type="button">Тихий старт</button><button id="review-back" type="button">К меню</button>'))
            soup.select_one('#phone-shortcuts').attrs.pop('hidden',None)
            soup.select_one('.phone-conversation').append(snippet('<p class="review-note">Образец переходов. Голос и микрофон не подключены.</p>'))
            soup.select_one('.phone-diagnostics-grid').clear();soup.select_one('.phone-diagnostics-grid').append(snippet('<section><h2>Состояние модели</h2><p id="review-state"></p><p id="review-light-text"></p><div id="review-meter" class="preview-meter" aria-hidden="true"></div></section><section><h2>Последние действия</h2><ol id="review-history"></ol></section>'))
            soup.select_one('.operator-settings-panel .panel-heading p').string='Здесь те же параметры, что в пульте. Изменения хранятся только в этой вкладке; на устройство ничего не отправляется.'
            soup.select_one('.operator-footer').clear();soup.select_one('.operator-footer').append('Интерактивный образец, не подключённый к физическому телефону.')
        # Only known preview controllers may issue local intents.
        assert not soup.select('form[action]') and '/stand/logout' not in str(soup)
        (out/dst).write_text(str(soup),encoding='utf-8')
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('out',type=Path);build(parser.parse_args().out)
