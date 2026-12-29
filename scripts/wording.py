"""The user's own words inside a recorded request, and two plain checks on a sentence for the reader."""
import json
import re

EMPTY=('未知','待定','见上','详见证据','操作有误','执行失败','无法判断','未确定','无','没有','同上','暂无')
QUESTION_REPLY=re.compile(r'<send_user_message_question_reply>(.*?)</send_user_message_question_reply>',re.S)
def codes_of(nodes,keys,text=''):
    """Internal labels that must not stand in for an explanation: the short keys the read command shows, and long
    identifiers of the record. Plain words are not labels, and neither is a short key that the record itself uses,
    such as a machine type called N2. The export's own numbering (G20, T01) is shown to nobody, so a sentence
    cannot have taken it from there: the G20 summit is a summit."""
    found=set()
    for k,n in nodes.items():
        for value in (k,n.get('span')):
            if value and re.fullmatch(r'[a-fA-F0-9]{16,64}',value):found.add(value.casefold())
        if keys.get(k):found.add(keys[k].casefold())
    words=set(re.findall(r'[A-Za-z]\d+',text))
    return {c for c in found if not (re.fullmatch(r'n\d+',c) and c.upper() in words)}

def mentions_code(text,codes):
    if re.search(r'(?:证据|引用|问题|发现|见)\s*[EIFR]\d{1,3}(?![A-Za-z0-9-])',text):return True
    for hit in re.finditer(r'[A-Za-z0-9]+(?:[_.:-]+[A-Za-z0-9]+)*',text):
        if hit.group().casefold() not in codes:continue
        before,after=text[:hit.start()].rstrip(),text[hit.end():].lstrip()
        named=re.search(r'(?:节点|证据|代号|编号|步骤|引用|span)\s*$',before,re.I)
        business=re.match(r'(?:快捷键|按键|航站楼|显卡|机型|系列|实例|型号|GPU\b)',after,re.I) or re.search(r'(?:按下|快捷键|键盘|航站楼|显卡)$',before)
        if named or not business:return True
    return False

def fault(value,limit,codes,lines=False):
    """Why a reader-facing sentence cannot be used, or None."""
    if not isinstance(value,str) or not value.strip():return '缺少内容'
    text=value.strip()
    if '\n' in text and not lines:return '需要写成一行'
    if len(text)>limit:return f'最多 {limit} 字，现在 {len(text)} 字'
    if text.rstrip('。') in EMPTY:return '要写出具体事实，或说明缺少哪条证据'
    if mentions_code(text,codes):return '不要用节点编号代替说明，写清是哪个动作'
    return None

def user_words(value):
    """The user's own words. The assistant's questions and offered options are left out."""
    def parts(v):
        if isinstance(v,str):yield v
        elif isinstance(v,list):
            for p in v:yield from parts(p)
        elif isinstance(v,dict):
            # Some providers put tool results into a message of the user. They are nobody's words.
            if v.get('role') not in (None,'user') or v.get('type') in ('tool_result','function_call_output'):return
            for k in ('content','text','answer','messages'):
                if k in v:yield from parts(v[k])
    for text in parts(value):
        for i,piece in enumerate(QUESTION_REPLY.split(text)):
            if i%2:
                try:answers=json.loads(piece)
                except ValueError:continue
                for row in answers if isinstance(answers,list) else []:
                    if isinstance(row,dict):yield from parts(row.get('answer'))
            elif piece.strip():yield piece.split('<send_user_message_question_reply>')[0]

def last_request(value):
    """What the user asked last when the input holds a whole conversation, and whether something came before it."""
    rows=value.get('messages',value.get('history')) if isinstance(value,dict) else value
    if not isinstance(rows,list) or not any(isinstance(m,dict) and m.get('role') for m in rows):return value,False
    said=[bool(isinstance(m,dict) and m.get('role')=='user' and ' '.join(user_words(m)).strip()) for m in rows]
    if True not in said:return value,False
    end=len(said)-1-said[::-1].index(True);start=end
    while start and said[start-1]:start-=1
    return rows[start:end+1],any(said[:start])
