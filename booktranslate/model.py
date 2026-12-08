from dataclasses import asdict, dataclass, field
from pathlib import Path
import hashlib
import json
import re

SCHEMA_VERSION = 2


@dataclass(frozen=True)
class Config:
    model: str = 'translategemma:12b'
    base_url: str = 'http://127.0.0.1:11434'
    num_ctx: int = 4096
    num_predict: int = 2048
    max_chars: int = 900
    temperature: float = 0.0
    timeout: int = 600
    retries: int = 2
    source_lang: str = 'en'
    ocr: bool = False
    ocr_language: str = 'eng'
    preserve_visual_blocks: bool = False
    glossary: list = field(default_factory=list)

    def __post_init__(self):
        if not 100 <= self.max_chars <= 4000:
            raise ValueError('max_chars must be 100..4000')
        if self.num_ctx < 4096 or not 256 <= self.num_predict < self.num_ctx:
            raise ValueError('Context must be >=4096 and reserve room for output')
        if self.source_lang not in ('en', 'he'):
            raise ValueError('Supported source languages: en, he')
        if not self.model.strip() or self.timeout <= 0 or not 1 <= self.retries <= 5:
            raise ValueError('Invalid model, timeout or retries')

    def to_dict(self):
        return asdict(self)


@dataclass
class Block:
    id: str
    text: str
    kind: str
    location: str
    meta: dict = field(default_factory=dict)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def split_text(text, limit=900):
    """Lossless character bound; prefer sentence / whitespace boundaries."""
    if limit < 1:
        raise ValueError('limit must be positive')
    parts = []
    while len(text) > limit:
        window = text[:limit]
        endings = list(re.finditer(r'[.!?][\s]+|\n\n', window))
        cut = endings[-1].end() if endings and endings[-1].end() >= limit//3 else 0
        if not cut:
            spaces = list(re.finditer(r'\s+', window))
            cut = spaces[-1].end() if spaces else limit
        parts.append(text[:cut])
        text = text[cut:]
    if text:
        parts.append(text)
    return parts


def add_text(blocks, text, kind, location, config, *,preserve_whitespace=False, **meta):
    ids = []
    for part in split_text(text, config.max_chars):
        if not part.strip():
            continue
        bid = f'b{len(blocks)+1:07d}'
        blocks.append(Block(bid, part if preserve_whitespace else part.strip(), kind, location, meta.copy()))
        ids.append(bid)
    return ids


def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)
