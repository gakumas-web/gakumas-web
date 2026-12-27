"""按上游 CSV 的字段类型规则读取引擎表，同时支持已固定的历史 JSON 来源。"""
import hashlib
import json
from pathlib import Path
import re


class StageColumnError(ValueError):
    """只标识严格舞台解析器已确认的列数错误，其他解析失败不参与去重。"""

    def __init__(self, record, expected, actual):
        self.record = record
        self.expected = expected
        self.actual = actual
        super().__init__(f'引擎舞台 CSV 列数异常：记录 {record}，预期 {expected}，实际 {actual}')


def parse_csv(raw,*,table=None):
    # 与固定上游的 parseCsvRows 一致：引号可从字段中途开始，空行在取表头前过滤。
    text=raw.decode();rows=[];row=[];field=[];quoted=False;index=0
    def end_row():
        nonlocal row,field
        value=''.join(field);row.append(value)
        if len(row)>1 or value:rows.append(row)
        row=[];field=[]
    while index<len(text):
        char=text[index]
        if quoted:
            if char!='"':field.append(char)
            elif index+1<len(text) and text[index+1]=='"':field.append('"');index+=1
            else:quoted=False
        elif char=='"':quoted=True
        elif char==',':row.append(''.join(field));field=[]
        elif char in ('\r','\n'):
            if char=='\r' and index+1<len(text) and text[index+1]=='\n':index+=1
            end_row()
        else:field.append(char)
        index+=1
    if row or field:end_row()
    if not rows:return []
    header,*rows=rows
    def value(field):
        if field=='TRUE':return True
        if field=='FALSE':return False
        if re.fullmatch('[0-9]+',field):return int(field)
        return field
    records=[]
    for row in rows:
        if table=='stages' and len(row)!=len(header):
            # 上游 9a022b03 拆开粘连的 220/221 后，220 少了末尾空列。
            # 仅接受补空后与已部署 40910be4 的完整记录逐字段一致的行。
            if len(row)+1==len(header) and header[-1]=='linkTurnCounts':
                record=dict(zip(header,map(value,[*row,''])))
                canonical=json.dumps(record,ensure_ascii=False,sort_keys=True,separators=(',',':'))
                if hashlib.sha256(canonical.encode()).hexdigest()=='75b2996860d7a3b2b323d7cc897f8fa2021c055323f67871f1939b85f8ac8b7b':
                    records.append(record)
                    continue
            raise StageColumnError(row[0],len(header),len(row))
        records.append(dict(zip(header,map(value,row))))
    return records


def read_table(source,name):
    source=Path(source);legacy=source/'json'/f'{name}.json'
    if legacy.exists():return json.loads(legacy.read_bytes())
    return parse_csv((source/'csv'/f'{name}.csv').read_bytes(),table=name)
