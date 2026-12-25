# -*- coding: utf-8 -*-
"""按 CONTRACT.md 生成前端测试加密数据到 tests_frontend/fixtures/site/。
密码只从工程根 .env.local 读取，绝不硬编码或写入任何产物。
"""
import gzip
import hashlib
import json
import pathlib
import re
import shutil

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / 'tests_frontend'
SITE_DIR = TESTS_DIR / 'fixtures' / 'site'


def read_password():
    env_path = ROOT / '.env.local'
    for line in env_path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line.startswith('READER_PASSWORD='):
            return line.split('=', 1)[1].strip().strip('"').strip("'")
    raise RuntimeError('.env.local 中未找到 READER_PASSWORD')


def tokenize_index(text):
    """后端建索引切词：英文数字段 len>=2 收小写；汉字段收全部 1-gram 与 2-gram。"""
    tokens = set()
    for seg in re.findall(r'[A-Za-z0-9]+|[一-鿿]+', text):
        if re.fullmatch(r'[A-Za-z0-9]+', seg):
            if len(seg) >= 2:
                tokens.add(seg.lower())
        else:
            if len(seg) == 1:
                tokens.add(seg)
            else:
                for ch in seg:
                    tokens.add(ch)
                for i in range(len(seg) - 1):
                    tokens.add(seg[i:i + 2])
    return tokens


def query_tokens(q):
    """前端查询切词：按空白分词项；汉字段长 1 收单字，长>=2 只收 2-gram；英文数字 len>=2 收小写。"""
    out = set()
    for term in q.split():
        for seg in re.findall(r'[A-Za-z0-9]+|[一-鿿]+', term):
            if re.fullmatch(r'[A-Za-z0-9]+', seg):
                if len(seg) >= 2:
                    out.add(seg.lower())
            else:
                if len(seg) == 1:
                    out.add(seg)
                else:
                    for i in range(len(seg) - 1):
                        out.add(seg[i:i + 2])
    return sorted(out)


def bucket_id(token):
    return int(hashlib.sha256(token.encode('utf-8')).hexdigest()[6:8], 16)


def encrypt_bin(obj, key, salt_bytes):
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    gz = gzip.compress(raw, mtime=0)
    nonce = hashlib.sha256(b'nonce:' + salt_bytes + gz).digest()[:12]
    ct = AESGCM(key).encrypt(nonce, gz, None)
    return nonce + ct


def build_articles():
    """构造 30 篇假讲稿。精确控制：
    - 恰好 2 篇同时含「黄乐」「幕后」
    - 另外 5 篇只含「黄乐」不含「幕后」（合计 7 篇含「黄乐」）
    - 5 篇正文含「黄仁勋」但标题刻意不含「黄仁勋」（检验全文搜索搜的是正文）
    - 10 篇正文含 NVIDIA/nvidia（检验英文 token 与大小写）
    """
    articles = []
    topics = [
        '园艺修剪与春季施肥心得', '家常面食发酵的火候控制', '篮球半场战术与体能分配',
        '天文观测入门与光污染', '行书笔法与碑帖临摹', '岩茶冲泡水温与出汤时间',
        '围棋定式变化的取舍', '城市徒步路线与补给安排', '咖啡烘焙曲线记录',
        '木工榫卯结构实操笔记', '古典乐配器与录音效果', '阳台番茄种植日记',
        '旧相机机械快门保养', '长途骑行装备清单复盘', '篆刻刀法与印石选择',
        '烘焙笔记 第15期 & 心得 <观察>', '星空摄影堆栈降噪流程', '传统建筑斗拱结构漫谈',
        '葡萄酒单宁与醒酒时间', '海水鱼缸水质维护记录', '登山鞋耐磨测试与保养',
        '钢琴调律基础与音准听辨', '植物标本压制与装帧', '陶瓷釉色窑变记录',
        '帆船逆风航行角度原理', '古籍修复纸张纤维处理', '滑雪板打蜡与雪温对应',
        '深空星系命名规则趣谈', '民族乐器音色比较', '未标日期的一篇整理稿',
    ]
    filler = (
        '今天我们把上一期留下的问题继续往下聊，很多朋友在评论区留言说想听更具体的例子，'
        '那我就不绕弯子，直接从一个普通人生活里能碰到的场景讲起。事情的经过其实没有外界传的那么玄乎，'
        '关键还是在于信息差和执行层面的细节，下面我分几点慢慢说，大家可以对照自己的情况来听。'
    )
    other_filler = (
        '这一段我们聊点轻松的话题，窗外天气不错，泡一杯热茶慢慢讲。无论做什么手艺活，基本功都是绕不过去的，'
        '看似简单的一招一式，真正做起来才知道里面有多少讲究。希望大家听完能有一点自己的体会。'
    )

    for k in range(30):
        vid = f't{k:010d}'
        date = '2026-12-' + f'{20 - (k % 20):02d}' if k % 7 != 3 else f'2026-{11 - (k % 3):02d}-15'
        if k == 29:
            date = ''
        tab = 'streams' if k % 2 == 0 else 'videos'
        duration = 3600 + k * 137

        if k < 7:
            title = f'行业对谈纪要 第{k+1:02d}期'
        elif k < 12:
            title = f'深夜漫谈笔记（{k+1}）'
        else:
            title = topics[k] if k >= 12 else f'专题整理第{k+1}期'

        # 每篇 9 段，基础段落
        paras_text = [filler for _ in range(9)]

        # 黄乐 / 幕后 严格分配
        if k in (0, 1):
            paras_text[3] = (
                '说到这里就得提一句圈子里的事，很多人觉得台前风光都是一个人的本事，'
                '其实黄乐当年在这个圈子里摸爬滚打了很多年，台前那些风光背后的幕后故事，'
                '外人是很难看全的，今天我只挑能公开讲的部分给大家捋一捋来龙去脉。'
            )
        elif k in (2, 3, 4, 5, 6):
            paras_text[4] = (
                '昨天翻资料又看到黄乐早年的一段访谈记录，那次他主要讲的是行业早期的选择，'
                '语气很平和，没有什么惊人的观点，但胜在实在，把当时为什么那么做交代得清清楚楚。'
            )
            # 确保不含「幕后」
            assert '幕后' not in paras_text[4]

        # 芯片 / 半导体（前 12 篇）
        if k < 12:
            paras_text[5] = (
                '再往深里说就离不开芯片了，这两年半导体行业的供需变化非常快，'
                '先进制程的良率和封装产能决定了下游厂商能不能按时交货，供应链上每一环都在绷紧神经。'
            )

        # 黄仁勋（7..11 共 5 篇正文含，标题不含）
        if 7 <= k < 12:
            paras_text[2] = (
                '有位观众问我怎么看黄仁勋最近的判断，我觉得他讲话一向很直接，'
                '看问题抓得住主线，不过具体到公司战略怎么落地，还得看接下来几个季度的实际动作。'
            )

        # NVIDIA（前 10 篇正文含）
        if k < 10:
            tag = 'NVIDIA' if k % 3 != 1 else 'nvidia'
            paras_text[6] = (
                f'从技术生态来看，{tag} 这一代产品的重心明显放在了数据中心和推理需求上，'
                '开发者社区的适配速度也很快，这也是为什么做底层框架的团队都在盯着它的路线图。'
            )

        # 无关话题补足（12..29 不加行业关键词）
        if k >= 12:
            paras_text[2] = other_filler
            paras_text[3] = other_filler
            paras_text[4] = other_filler
            paras_text[5] = other_filler
            paras_text[6] = other_filler

        if k == 1:
            paras_text[7] = '顺便做个纯文本测试：正文里如果出现 <b>加粗标签</b> 或 & 符号，页面应该原样当文字显示，不能变成 HTML。'

        paragraphs = [
            {'t': i * 95 + 12, 'text': txt}
            for i, txt in enumerate(paras_text)
        ]
        articles.append({
            'vid': vid,
            'title': title,
            'url': f'https://www.youtube.com/watch?v={vid}',
            'date': date,
            'tab': tab,
            'duration': duration,
            'chars': sum(len(p['text']) for p in paragraphs),
            'has_ts': (k != 28),
            'paragraphs': paragraphs,
        })

    # 按 date 倒序排（无日期最后），分配 idx
    articles.sort(key=lambda a: a['date'] or '0000-00-00', reverse=True)
    items = []
    for i, a in enumerate(articles):
        a['idx'] = i
        items.append({
            'idx': i, 'vid': a['vid'], 'title': a['title'], 'date': a['date'],
            'tab': a['tab'], 'duration': a['duration'], 'chars': a['chars'],
            'url': a['url'], 'has_ts': a['has_ts'],
        })
    return articles, items


def main():
    pw = read_password()
    salt_hex = (ROOT / 'salt.hex').read_text(encoding='utf-8').strip()
    salt_bytes = bytes.fromhex(salt_hex)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt_bytes, iterations=210000)
    key = kdf.derive(pw.encode('utf-8'))

    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR)
    (SITE_DIR / 'data' / 'p').mkdir(parents=True)
    (SITE_DIR / 'data' / 'idx').mkdir(parents=True)

    # config.json 明文
    cfg = {'salt_hex': salt_hex, 'iterations': 210000, 'site_title': '讲稿整理阅读库'}
    (SITE_DIR / 'data' / 'config.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')

    articles, items = build_articles()

    # 单篇 .bin
    for a in articles:
        doc = {
            'vid': a['vid'], 'title': a['title'], 'url': a['url'], 'date': a['date'],
            'duration': a['duration'], 'chars': a['chars'], 'has_ts': a['has_ts'],
            'paragraphs': a['paragraphs'],
        }
        (SITE_DIR / 'data' / 'p' / f"{a['vid']}.bin").write_bytes(encrypt_bin(doc, key, salt_bytes))

    # catalog.bin
    cat = {
        'site_title': '讲稿整理阅读库',
        'synced_at': '2026-12-25 21:30',
        'source_commit': 'fixture01',
        'count': len(items),
        'items': items,
    }
    (SITE_DIR / 'data' / 'catalog.bin').write_bytes(encrypt_bin(cat, key, salt_bytes))

    # 索引
    postings = {}
    for a in articles:
        full_text = a['title'] + '\n' + '\n'.join(p['text'] for p in a['paragraphs'])
        for tk in tokenize_index(full_text):
            postings.setdefault(tk, []).append(a['idx'])

    buckets = [dict() for _ in range(256)]
    for tk, idxs in postings.items():
        buckets[bucket_id(tk)][tk] = sorted(set(idxs))
    for b in range(256):
        (SITE_DIR / 'data' / 'idx' / f'b{b:03d}.bin').write_bytes(encrypt_bin(buckets[b], key, salt_bytes))

    # 拷贝模板
    for name in ('index.html', 'read.html'):
        shutil.copy2(ROOT / 'templates' / name, SITE_DIR / name)

    # 计算预期值并做暴力交叉核对
    def expected_count(q):
        tks = query_tokens(q)
        if not tks:
            return 0
        lists = [set(buckets[bucket_id(tk)].get(tk, [])) for tk in tks]
        inter = set.intersection(*lists)
        return len(inter)

    exp_hl = expected_count('黄乐')
    exp_hl_mh = expected_count('黄乐 幕后')
    exp_brute_hl = sum(1 for a in articles if '黄乐' in ''.join(p['text'] for p in a['paragraphs']))
    exp_brute_both = sum(1 for a in articles if '黄乐' in ''.join(p['text'] for p in a['paragraphs']) and '幕后' in ''.join(p['text'] for p in a['paragraphs']))
    assert exp_hl == exp_brute_hl == 7, (exp_hl, exp_brute_hl)
    assert exp_hl_mh == exp_brute_both == 2, (exp_hl_mh, exp_brute_both)

    # 选一个同时含黄乐、幕后、芯片、NVIDIA 的目标篇做阅读器测试
    target = next(a for a in articles if a['idx'] in sorted(set.intersection(*[set(buckets[bucket_id(tk)][tk]) for tk in query_tokens('黄乐 幕后')])) and any('NVIDIA' in p['text'].upper() for p in a['paragraphs']))
    q_in_read = '黄乐 幕后'
    expected_read_hits = sum(p['text'].count('黄乐') + p['text'].count('幕后') for p in target['paragraphs'])

    expected = {
        'article_count': 30,
        'search': {
            '黄乐': exp_hl,
            '黄乐 幕后': exp_hl_mh,
            '火星人': expected_count('火星人'),
            '黄仁勋': expected_count('黄仁勋'),
            'nvidia': expected_count('nvidia'),
            '芯片': expected_count('芯片'),
        },
        'target_read': {
            'vid': target['vid'],
            'title': target['title'],
            'q': q_in_read,
            'expected_marks': expected_read_hits,
            'paragraph_count': len(target['paragraphs']),
            'first_t': target['paragraphs'][0]['t'],
        },
        'month_with_date_prefix': '2026-12',
        'forbidden_before_unlock': [a['title'] for a in articles[:5]] + ['黄乐', '黄仁勋', '测试讲稿'],
    }
    (TESTS_DIR / 'expected.json').write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(expected['search'], ensure_ascii=False))
    print('target vid:', target['vid'], 'expected_read_marks:', expected_read_hits)
    print('FIXTURES READY:', SITE_DIR)


if __name__ == '__main__':
    main()
