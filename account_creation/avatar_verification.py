"""裁剪预览与主页头像的非 AI 图像核对；只持久化不可直接还原的特征。"""
import io
import json
import math

from PIL import Image, ImageFilter, ImageStat


def _difference_hash(image, vertical=False):
    width, height = (16, 17) if vertical else (17, 16)
    values = list(image.resize((width, height), Image.Resampling.LANCZOS).get_flattened_data())
    bits = 0
    for y in range(16):
        for x in range(16):
            index = y * width + x
            neighbor = index + (width if vertical else 1)
            bits = (bits << 1) | (values[neighbor] - values[index] > 2)
    return f'{bits:064x}'


def image_signature(content):
    """取圆形头像内的中心区域，忽略边框、蒙层和压缩产生的细微差异。"""
    with Image.open(io.BytesIO(content)) as source:
        picture = source.convert('RGB')
    return _picture_signature(picture)


def _picture_signature(picture):
    width, height = picture.size
    if min(width, height) < 32 or not 0.95 < width / height < 1.05:
        raise ValueError('头像截图尺寸无法核对')
    picture = picture.crop((round(width * .18), round(height * .18), round(width * .82), round(height * .82)))
    picture = picture.resize((64, 64), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.7))
    stats = ImageStat.Stat(picture)
    gray = picture.convert('L')
    result = {'version': 1, 'horizontal': _difference_hash(gray), 'vertical': _difference_hash(gray, True),
              'mean': [round(v, 2) for v in stats.mean], 'std': [round(v, 2) for v in stats.stddev]}
    return json.dumps(result, separators=(',', ':'))


def parse_signature(text):
    try:
        if not isinstance(text, str) or len(text) > 1024:
            raise ValueError
        value = json.loads(text)
        if set(value) != {'version', 'horizontal', 'vertical', 'mean', 'std'} or value['version'] != 1:
            raise ValueError
        for key in ('horizontal', 'vertical'):
            if not isinstance(value[key], str) or len(value[key]) != 64:
                raise ValueError
            int(value[key], 16)
        for key in ('mean', 'std'):
            if not isinstance(value[key], list) or len(value[key]) != 3:
                raise ValueError
            if any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 255 for v in value[key]):
                raise ValueError
        return value
    except (ValueError, TypeError, KeyError):
        raise ValueError('头像核对特征无效') from None


def signatures_match(expected, actual):
    first, second = parse_signature(expected), parse_signature(actual)
    difference = sum((int(first[key], 16) ^ int(second[key], 16)).bit_count() for key in ('horizontal', 'vertical'))
    return (difference <= 40
            and max(abs(a-b) for a, b in zip(first['mean'], second['mean'])) <= 12
            and max(abs(a-b) for a, b in zip(first['std'], second['std'])) <= 18)


def photo_matches_signature(expected, content):
    """大图可能保留原比例；仅尝试覆盖较大范围的方形裁剪，不放宽匹配阈值。"""
    parse_signature(expected)
    with Image.open(io.BytesIO(content)) as source:
        picture = source.convert('RGB')
    width, height = picture.size
    if min(width, height) < 160 or width * height > 25_000_000:
        return False
    seen = set()
    for scale in (1, .85, .7):
        side = round(min(width, height) * scale)
        # 首先核对居中裁剪；然后检查有限位置，适应预览自动裁剪的位置变化。
        for x_fraction in (.5, 0, .25, .75, 1):
            for y_fraction in (.5, 0, .25, .75, 1):
                left, top = round((width-side)*x_fraction), round((height-side)*y_fraction)
                bounds = left, top, left+side, top+side
                if bounds in seen:
                    continue
                seen.add(bounds)
                if signatures_match(expected, _picture_signature(picture.crop(bounds))):
                    return True
    return False
