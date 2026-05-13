
import logging
import traceback
from paddleocr import PaddleOCR

logger = logging.getLogger(__name__)


def _get_config(key, default):
    """安全读取 Flask app config，无 app context 时返回默认值"""
    try:
        from flask import current_app
        return current_app.config.get(key, default)
    except RuntimeError:
        return default


class OCRResultParser:
    """OCR 结果解析器"""

    @staticmethod
    def safe_extract(result, threshold=0.8):
        if not result:
            return ""

        clean_texts = []

        def recursive_search(node):
            """使用递归无死角遍历所有嵌套结构 (List, Tuple, Dict, Object)"""
            if isinstance(node, dict):
                if 'text' in node and 'score' in node:
                    if float(node['score']) >= threshold:
                        clean_texts.append(str(node['text']).strip())
                    return
                for v in node.values():
                    recursive_search(v)
            elif isinstance(node, (list, tuple)):
                if len(node) >= 2 and isinstance(node[0], str) and isinstance(node[1], (float, int)):
                    if float(node[1]) >= threshold:
                        clean_texts.append(str(node[0]).strip())
                    return
                for item in node:
                    recursive_search(item)
            elif hasattr(node, '__dict__'):
                recursive_search(vars(node))

        try:
            recursive_search(result)
        except Exception as e:
            logger.error(f"OCR 解析异常: {e}")

        return "\n".join(clean_texts)


class LegalOCREngine:
    def __init__(self):
        self._engine = None

    def _get_engine(self):
        """延迟加载单例引擎"""
        if self._engine is None:
            logger.info("OCR 引擎首次加载中...")
            self._engine = PaddleOCR(
                use_angle_cls=_get_config('OCR_USE_ANGLE_CLS', True),
                lang=_get_config('OCR_LANG', 'ch'),
                enable_mkldnn=_get_config('OCR_ENABLE_MKLDNN', False),
            )
        return self._engine

    def extract_text(self, img_input):
        try:
            threshold = _get_config('OCR_CONFIDENCE_THRESHOLD', 0.85)
            raw_result = self._get_engine().ocr(img_input)
            return OCRResultParser.safe_extract(raw_result, threshold)
        except Exception as e:
            logger.error(f"OCR 调用失败: {e}")
            return ""


legal_ocr_engine = LegalOCREngine()