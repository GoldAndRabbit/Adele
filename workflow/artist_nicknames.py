"""Chinese fan names used in posting copy, in preferred display order."""
import re
import unicodedata

NICKNAMES = {
    'Lorde': ('神婆', '洛奶'), 'Katy Perry': ('水果姐',), 'Taylor Swift': ('霉霉',),
    'Olivia Rodrigo': ('娅娅',), 'Shakira': ('狼姐',), 'Dua Lipa': ('啪姐',),
    'Eminem': ('姆爷',), 'Adele': ('阿呆',), 'Sabrina Carpenter': ('匠妹',),
    'Lady Gaga': ('嘎嘎',), 'Ed Sheeran': ('黄老板',), 'Justin Timberlake': ('贾老板',),
    'Bruno Mars': ('火星哥',), 'Rihanna': ('日日',), 'John Legend': ('传奇哥',),
    'The Weeknd': ('盆栽',), 'Billie Eilish': ('碧梨',), 'Sam Smith': ('骚姆',),
    'Harry Styles': ('哈卷',), 'One Direction': ('小破团',), 'Beyoncé': ('Bee姐',),
    'Kendrick Lamar': ('喇嘛',), 'Imagine Dragons': ('梦龙',), 'Justin Bieber': ('B宝',),
    'Chappell Roan': ('插排',), 'Ariana Grande': ('A妹',),
    'Drake': ('公鸭',), 'Nicki Minaj': ('麻辣鸡',), 'Future': ('未来小子',),
    'Daft Punk': ('蠢朋克',), 'Kanye West': ('侃爷',), 'Snoop Dogg': ('狗爷',),
    'Dr. Dre': ('德瑞博士',), '50 Cent': ('五角',), 'Lana Del Rey': ('打雷姐',),
    'Post Malone': ('马龙',), 'Calvin Harris': ('高富帅',), 'Bad Bunny': ('坏痞兔',),
    'BLACKPINK': ('粉墨',), 'BTS': ('防弹少年团',), 'OneRepublic': ('共和时代',),
    'Linkin Park': ('林肯公园',), 'Coldplay': ('酷玩',), 'Doja Cat': ('豆荚猫',),
    'Miley Cyrus': ('麦莉',), 'Selena Gomez': ('傻脸娜',), 'Charlie Puth': ('断眉',),
    'Shawn Mendes': ('萌德',), 'Camila Cabello': ('卡妹',), 'Cardi B': ('卡姐',),
    'Megan Thee Stallion': ('马冬梅',), 'ROSÉ': ('朴彩英',), 'Jung Kook': ('田柾国',),
    'Pharrell Williams': ('菲董',), 'Dido': ('蒂朵',), 'Sia': ('洗牙',),
    'Charli XCX': ('洗茶',), 'Lil Wayne': ('小韦恩',), 'Kanye': ('侃爷',),
    'SZA': ('SZA',), 'Migos': ('Migos',), 'JAY-Z': ('JAY-Z',), 'Jay-Z': ('JAY-Z',),
}

def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))

def artist_nicknames(credit, curated=None):
    names = [curated] if isinstance(curated, str) else list(curated or [])
    normalized = normalize(credit or '')
    matches = []
    for artist, aliases in NICKNAMES.items():
        match = re.search(r'(?<![a-z0-9])' + re.escape(normalize(artist)) + r'(?![a-z0-9])', normalized)
        if match:
            matches.append((match.start(), aliases))
    for _, aliases in sorted(matches):
        names.extend(aliases)
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
