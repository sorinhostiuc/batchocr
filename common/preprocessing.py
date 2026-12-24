"""
Preprocessing OpenCV pentru scanuri înainte de OCR.

Pipeline-ul standard: grayscale → CLAHE → deskew → denoise → sharpen → binarization.
Aplicat pe imagini PIL înainte de a fi date la Tesseract/Surya/Docling.

Opțiuni adiționale pentru păstrarea diacriticelor (ă,â,î,ș,ț):
- CLAHE: contrast local adaptiv — evidențiază semnele diacritice mici
- Sharpen: filtru Laplacian — accentuează marginile fine (căciulița, virgula)
- Bilateral filter: alternativă la median blur care păstrează muchiile

Dependențe: opencv-python, numpy, Pillow. Toate sunt importate lazy pentru ca
PyInstaller să nu forțeze bundling-ul când preprocessing-ul e dezactivat.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .geometry import (
    compose_matrices, identity_matrix, image_geometry,
    matrix_for_rotation, pixel_center_matrix_to_edges,
)

if TYPE_CHECKING:
    from PIL import Image as PILImage


def preprocess_for_ocr(
    img: "PILImage.Image",
    deskew: bool = True,
    binarize: bool = True,
    denoise: bool = True,
    auto_rotate: bool = True,
    auto_crop: bool = False,
    remove_punch_holes: bool = False,
    denoise_level: str | int = "light",
    denoise_method: str = "auto",
    binarize_method: str = "adaptive",
    adaptive_block_size: int = 31,
    adaptive_c: int = 15,
    clahe: bool = False,
    clahe_clip_limit: float = 2.0,
    sharpen: bool = False,
    sharpen_strength: float = 1.0,
    illum_norm: bool = False,
    morph_open: bool = False,
    morph_open_kernel: int = 2,
    morph_repair: bool = False,
    morph_repair_kernel: int = 2,
    upscale: float = 1.0,
) -> "PILImage.Image":
    """Preprocessing complet pentru OCR, cu accent pe păstrarea diacriticelor.

    Parametri noi:
    - auto_crop: decupează automat marginile negre de scanner (conservator, max 12%/latură)
    - remove_punch_holes: elimină găurile negre de perforator din marginile paginii
    - illum_norm: normalizează iluminarea (împarte la o versiune blurată) — elimină umbre/vignetare
    - morph_open: deschidere morfologică după binarizare — șterge pete mici fără a atinge diacriticele
    - morph_open_kernel: dimensiunea kernelului (2-5, default 2)
    - morph_repair: dilatare ușoară — repară litere întrerupte (risc: poate lipi diacriticele)
    - morph_repair_kernel: dimensiunea kernelului (2-3, default 2)
    - upscale: factor de scalare (1.0=original, 2.0=dublu) — face diacriticele fizic mai mari
    """
    try:
        import cv2
        import numpy as np
        from PIL import Image
    except ImportError:
        return img

    # Transparent document pixels represent paper, not the hidden RGB color.
    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        paper = Image.new("RGBA", rgba.size, "white")
        img_rgb = Image.alpha_composite(paper, rgba).convert("RGB")
    else:
        img_rgb = img.convert("L") if img.mode == "L" else img.convert("RGB")
    geometry_transformed = bool(img.info.get("batchocr_geometry_transformed", False))
    source_size, source_to_image = image_geometry(img)
    # PIL → array NumPy (RGB)
    arr = np.array(img_rgb)
    if arr.ndim == 2:
        gray = arr
    elif arr.ndim == 3 and arr.shape[2] == 4:
        gray = cv2.cvtColor(arr, cv2.COLOR_RGBA2GRAY)
    else:
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    # -1. Auto-crop margini negre de scanner (înainte de CLAHE / deskew / binarizare)
    if auto_crop:
        cropped, operation = auto_crop_black_borders(gray, cv2, return_transform=True)
        geometry_transformed = geometry_transformed or cropped is not gray
        source_to_image = compose_matrices(operation, source_to_image)
        gray = cropped

    # -0.5. Eliminare găuri de perforator din margini
    if remove_punch_holes:
        gray = remove_punch_holes_from_gray(gray, cv2)

    # 0. CLAHE
    if clahe:
        try:
            clip = float(clahe_clip_limit)
        except (TypeError, ValueError):
            clip = 2.0
        clip = max(0.5, min(5.0, clip))
        clahe_obj = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8))
        gray = clahe_obj.apply(gray)

    # 1. Denoise
    if denoise:
        h_value = _resolve_denoise_h(denoise_level)
        method = _resolve_denoise_method(denoise_method, h_value)
        gray = _apply_denoise(gray, h_value, method, cv2)

    # 2. Auto-rotate
    if auto_rotate:
        rotated, operation = _auto_rotate(gray, cv2, return_transform=True)
        geometry_transformed = geometry_transformed or rotated is not gray
        source_to_image = compose_matrices(operation, source_to_image)
        gray = rotated

    # 3. Deskew
    if deskew:
        straightened, operation = _deskew(gray, cv2, return_transform=True)
        geometry_transformed = geometry_transformed or straightened is not gray
        source_to_image = compose_matrices(operation, source_to_image)
        gray = straightened

    # 4. Sharpen
    if sharpen:
        try:
            strength = float(sharpen_strength)
        except (TypeError, ValueError):
            strength = 1.0
        strength = max(0.1, min(3.0, strength))
        gray = _sharpen(gray, strength, cv2)

    # 5. Illumination normalization — elimină umbre/vignetare
    if illum_norm:
        try:
            blurred = cv2.GaussianBlur(gray, (51, 51), 0)
            gray_f = gray.astype(np.float32)
            blurred_f = blurred.astype(np.float32)
            # Normalize: divide by local illumination. Keep paper near white
            # even when binarization is disabled; using 128 made previews gray.
            norm = gray_f * 255.0 / (blurred_f + 1e-6)
            gray = np.clip(norm, 0, 255).astype(np.uint8)
        except Exception:
            pass

    # 6. Binarization
    if binarize:
        method = str(binarize_method or "adaptive").lower()
        if method == "otsu":
            _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        elif method == "global":
            _, binary = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)
        else:
            try:
                block = int(adaptive_block_size)
            except (TypeError, ValueError):
                block = 31
            block = max(15, min(99, block))
            if block % 2 == 0:
                block += 1
            try:
                c_val = int(adaptive_c)
            except (TypeError, ValueError):
                c_val = 15
            c_val = max(-20, min(30, c_val))
            binary = cv2.adaptiveThreshold(
                gray, maxValue=255,
                adaptiveMethod=cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                thresholdType=cv2.THRESH_BINARY,
                blockSize=block, C=c_val,
            )
    else:
        binary = gray

    # 7. Morphological open — elimină pete mici (zgomot punctiform)
    if morph_open:
        try:
            k = max(2, min(5, int(morph_open_kernel)))
        except (TypeError, ValueError):
            k = 2
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        # OpenCV treats white pixels as foreground; our ink is black.
        binary = cv2.bitwise_not(cv2.morphologyEx(
            cv2.bitwise_not(binary), cv2.MORPH_OPEN, kernel, iterations=1,
        ))

    # 8. Morphological repair — dilatare ușoară, repară litere întrerupte
    #    ⚠ Risc: poate lipi diacriticele de literele de bază la kernel > 2
    if morph_repair:
        try:
            k = max(2, min(3, int(morph_repair_kernel)))
        except (TypeError, ValueError):
            k = 2
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        binary = cv2.erode(binary, kernel, iterations=1)

    # 9. Upscale — mărește imaginea înainte de OCR
    if upscale != 1.0:
        try:
            s = float(upscale)
        except (TypeError, ValueError):
            s = 1.0
        s = max(1.0, min(3.0, s))
        if s > 1.0:
            h, w = binary.shape[:2]
            binary = cv2.resize(binary, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC)
            out_h, out_w = binary.shape[:2]
            source_to_image = compose_matrices(
                [[out_w / w, 0, 0], [0, out_h / h, 0], [0, 0, 1]], source_to_image,
            )

    # OCR engines and the preview expect document polarity: dark text on light
    # paper. Some aggressive adaptive settings can flip that, especially with
    # negative C values after illumination normalization.
    if binarize:
        try:
            border = np.concatenate([
                binary[: max(1, binary.shape[0] // 40), :].ravel(),
                binary[-max(1, binary.shape[0] // 40):, :].ravel(),
                binary[:, : max(1, binary.shape[1] // 40)].ravel(),
                binary[:, -max(1, binary.shape[1] // 40):].ravel(),
            ])
            if float(border.mean()) < 127.0 or float((binary < 128).mean()) > 0.55:
                binary = cv2.bitwise_not(binary)
        except Exception:
            pass

    result = Image.fromarray(binary)
    result.info.update(img.info)
    result.info["batchocr_geometry_transformed"] = geometry_transformed
    result.info["batchocr_source_size"] = list(source_size)
    result.info["batchocr_source_to_image"] = source_to_image
    return result


def _resolve_denoise_h(level) -> int:
    """Convert denoise_level to numeric h value (3–30)."""
    if isinstance(level, (int, float)):
        return max(3, min(30, int(level)))
    level_str = str(level or "light").lower()
    mapping = {"light": 5, "medium": 12, "strong": 22}
    return mapping.get(level_str, 5)


def _resolve_denoise_method(method: str, h_value: int) -> str:
    """Resolve denoise method. 'auto' picks based on h value."""
    if method and method != "auto":
        return method
    # auto: light → median, medium → bilateral, strong → nlm
    if h_value <= 7:
        return "median"
    elif h_value <= 15:
        return "bilateral"
    else:
        return "nlm"


def _apply_denoise(gray, h: int, method: str, cv2):
    """Apply denoising with the given h value and method."""
    if method == "median":
        # h=3..7 → ksize=3, h=8..15 → ksize=5, h=16..30 → ksize=7
        if h <= 7:
            ksize = 3
        elif h <= 15:
            ksize = 5
        else:
            ksize = 7
        return cv2.medianBlur(gray, ksize)
    elif method == "bilateral":
        # Bilateral filter: edge-preserving. d=5, sigmaColor=h*3, sigmaSpace=h*3
        d = 5
        sigma = h * 3
        return cv2.bilateralFilter(gray, d, sigma, sigma)
    elif method == "nlm":
        # fastNlMeansDenoising: h direct
        return cv2.fastNlMeansDenoising(gray, None, h=float(h), templateWindowSize=7, searchWindowSize=21)
    else:
        return gray


def _sharpen(gray, strength: float, cv2):
    """Unsharp mask sharpening. strength 0.1–3.0, default 1.0."""
    import numpy as np

    # Gaussian blur the image
    blurred = cv2.GaussianBlur(gray, (3, 3), 1.0)
    # Unsharp mask: original + strength * (original - blurred)
    gray_f = gray.astype(np.float32)
    blurred_f = blurred.astype(np.float32)
    sharpened = gray_f + strength * (gray_f - blurred_f)
    return np.clip(sharpened, 0, 255).astype(np.uint8)


def is_blank_page(img: "PILImage.Image", *, ink_ratio_threshold: float = 0.0015) -> bool:
    """Heuristic for detecting pages that are effectively blank."""
    try:
        import numpy as np
    except ImportError:
        return False

    gray = img.convert("L")
    arr = np.array(gray)
    if arr.size == 0:
        return True
    ink = arr < 245
    ink_pixels = int(ink.sum())
    if not ink_pixels:
        return True
    ink_ratio = float(ink_pixels) / float(arr.size)
    if ink_ratio >= max(0.0, float(ink_ratio_threshold)):
        return False
    # Sparse text is still content: a page with a few words can occupy far
    # below 0.15% of an A4 scan. Ignore only tiny isolated scanner speckles.
    try:
        import cv2
        mask = ink.astype("uint8")
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if h >= 6 and w >= 2 and int(mask[y:y + h, x:x + w].sum()) >= 12:
                return False
        return True
    except ImportError:
        return ink_pixels < 12


def _geometry_result(image, return_transform: bool, matrix=None):
    return (image, matrix if matrix is not None else identity_matrix()) if return_transform else image


def _deskew(gray, cv2, *, return_transform=False):
    """Detectează unghiul de înclinare și îndreaptă textul."""
    import numpy as np

    angle = _hough_rotation_angle(gray, cv2)
    if angle is not None:
        pass
    else:
        inv = cv2.bitwise_not(gray)
        _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        coords = np.column_stack(np.where(thresh > 0))
        if len(coords) < 100:
            return _geometry_result(gray, return_transform)
        rect_angle = cv2.minAreaRect(coords)[-1]
        if rect_angle < -45:
            rect_angle = 90 + rect_angle
        angle = -rect_angle

    if abs(angle) < 0.3:
        return _geometry_result(gray, return_transform)
    if abs(angle) > max(0.5, _DESKEW_MAX_DEGREES):
        return _geometry_result(gray, return_transform)

    h, w = gray.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    result = cv2.warpAffine(
        gray, M, (w, h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )
    return _geometry_result(result, return_transform, pixel_center_matrix_to_edges(M))


import os as _os
from pathlib import Path as _Path

try:
    _OSD_MIN_CONFIDENCE = float(_os.environ.get("BATCHOCR_OSD_MIN_CONF", "6.0"))
except ValueError:
    _OSD_MIN_CONFIDENCE = 6.0
try:
    _DESKEW_MAX_DEGREES = float(_os.environ.get("BATCHOCR_DESKEW_MAX_DEG", "4.0"))
except ValueError:
    _DESKEW_MAX_DEGREES = 4.0
_AUTO_ROTATE_DISABLED = _os.environ.get("BATCHOCR_NO_AUTOROTATE") == "1"

_ORI_ONNX_SESSION = None
_ORI_ONNX_TRIED = False
_ORI_ONNX_URL = (
    "https://huggingface.co/monkt/paddleocr-onnx/resolve/main/classification/"
    "doc-ori/PP-LCNet_x1_0_doc_ori.onnx"
)


def auto_crop_black_borders(gray, cv2=None, *, max_crop_ratio: float = 0.12, return_transform=False):
    """Decupează conservator benzile negre de pe marginile unui scan (capac scanner).

    Nu decupează mai mult de `max_crop_ratio` (default 12%) pe fiecare latură
    și nu micșorează imaginea sub 64×64 px.
    """
    import numpy as np

    if gray is None or gray.ndim != 2:
        return _geometry_result(gray, return_transform)
    h, w = gray.shape[:2]
    if h < 80 or w < 80:
        return _geometry_result(gray, return_transform)

    max_y = max(1, int(h * max_crop_ratio))
    max_x = max(1, int(w * max_crop_ratio))

    def _is_dark_line(line) -> bool:
        return float(np.median(line)) < 68.0 or float((line < 85).mean()) >= 0.78

    y0 = 0
    while y0 < max_y and _is_dark_line(gray[y0, :]):
        y0 += 1

    y1 = h
    while (h - y1) < max_y and y1 > y0 + 64 and _is_dark_line(gray[y1 - 1, :]):
        y1 -= 1

    x0 = 0
    while x0 < max_x and _is_dark_line(gray[y0:y1, x0]):
        x0 += 1

    x1 = w
    while (w - x1) < max_x and x1 > x0 + 64 and _is_dark_line(gray[y0:y1, x1 - 1]):
        x1 -= 1

    # Mică margine de tranziție (2 px) doar pe laturile unde s-a găsit bandă neagră reală (>= 4 px)
    if y0 >= 4:
        y0 = min(max_y, y0 + 2)
    else:
        y0 = 0
    if (h - y1) >= 4:
        y1 = max(h - max_y, y1 - 2)
    else:
        y1 = h
    if x0 >= 4:
        x0 = min(max_x, x0 + 2)
    else:
        x0 = 0
    if (w - x1) >= 4:
        x1 = max(w - max_x, x1 - 2)
    else:
        x1 = w

    if (y1 - y0) < 64 or (x1 - x0) < 64:
        return _geometry_result(gray, return_transform)
    if x0 == 0 and y0 == 0 and x1 == w and y1 == h:
        return _geometry_result(gray, return_transform)
    return _geometry_result(
        gray[y0:y1, x0:x1].copy(), return_transform,
        [[1.0, 0.0, -float(x0)], [0.0, 1.0, -float(y0)], [0.0, 0.0, 1.0]],
    )


def remove_punch_holes_from_gray(gray, cv2=None):
    """Elimină găurile negre circulare de perforator din benzile marginale ale paginii."""
    import math
    import numpy as np

    if cv2 is None:
        try:
            import cv2 as _cv2
            cv2 = _cv2
        except ImportError:
            return gray

    if gray is None or gray.ndim != 2:
        return gray
    h, w = gray.shape[:2]
    if h < 120 or w < 120:
        return gray

    # Mască doar pe marginile unde apar perforații de biblioraft (stânga/dreapta 9%, sus/jos 8%)
    margin_x = max(18, int(w * 0.09))
    margin_y = max(18, int(h * 0.08))
    margin_mask = np.zeros((h, w), dtype=np.uint8)
    margin_mask[:, :margin_x] = 255
    margin_mask[:, w - margin_x :] = 255
    margin_mask[:margin_y, :] = 255
    margin_mask[h - margin_y :, :] = 255

    # Pixeli întunecați din margini
    _, dark = cv2.threshold(gray, 115, 255, cv2.THRESH_BINARY_INV)
    dark_margins = cv2.bitwise_and(dark, margin_mask)

    contours, _ = cv2.findContours(dark_margins, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return gray

    min_dim = min(h, w)
    min_diam = max(10, int(min_dim * 0.012))
    max_diam = max(28, int(min_dim * 0.07))
    out = None

    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if bw < min_diam or bh < min_diam or bw > max_diam or bh > max_diam:
            continue
        aspect = bw / max(1.0, float(bh))
        if aspect < 0.65 or aspect > 1.55:
            continue
        area = float(cv2.contourArea(cnt))
        if area < (min_diam * min_diam * 0.45):
            continue
        perim = float(cv2.arcLength(cnt, True))
        if perim <= 0:
            continue
        circularity = 4.0 * math.pi * area / (perim * perim)
        fill_ratio = area / max(1.0, float(bw * bh))
        if circularity < 0.58 or fill_ratio < 0.52:
            continue

        # Verificăm ca interiorul conturului să fie efectiv întunecat (gaură, nu literă goală)
        roi = gray[by : by + bh, bx : bx + bw]
        if roi.size == 0 or float(np.mean(roi)) > 145.0:
            continue

        if out is None:
            out = gray.copy()

        cx = bx + bw // 2
        cy = by + bh // 2
        radius = int(round(max(bw, bh) * 0.56)) + 3

        # Estimăm luminozitatea hârtiei din vecinătatea imediată
        pad = radius + 6
        patch = gray[max(0, cy - pad) : min(h, cy + pad), max(0, cx - pad) : min(w, cx + pad)]
        light_pixels = patch[patch >= 170]
        fill_val = int(np.median(light_pixels)) if light_pixels.size > 16 else 255
        cv2.circle(out, (cx, cy), radius, fill_val, thickness=-1)

    return out if out is not None else gray


def _orientation_onnx_model_path() -> _Path | None:
    """Returnează calea către PP-LCNet_x1_0_doc_ori.onnx dacă există (sau o descarcă opțional)."""
    env_path = _os.environ.get("BATCHOCR_ORI_ONNX_PATH", "").strip()
    if env_path:
        p = _Path(env_path)
        return p if p.is_file() else None

    cache_root = _Path(_os.environ.get("BATCHOCR_CACHE_DIR") or (_Path.home() / ".cache" / "batchocr"))
    model_path = cache_root / "orientation" / "PP-LCNet_x1_0_doc_ori.onnx"
    if model_path.is_file():
        return model_path

    if _os.environ.get("BATCHOCR_DOWNLOAD_ORI_ONNX") == "1":
        try:
            import urllib.request
            model_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = model_path.with_suffix(".onnx.tmp")
            urllib.request.urlretrieve(_ORI_ONNX_URL, str(tmp))
            if tmp.is_file() and tmp.stat().st_size > 100_000:
                tmp.replace(model_path)
                return model_path
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
    return None


def _detect_orientation_onnx(gray, cv2) -> int | None:
    """Detectează rotația de corecție (0/90/180/270° CW) cu PP-LCNet_x1_0_doc_ori ONNX.

    Returnează unghiul de rotație CW de aplicat imaginii (0, 90, 180, 270) sau
    `None` dacă onnxruntime / modelul nu e disponibil ori încrederea e prea mică.
    """
    global _ORI_ONNX_SESSION, _ORI_ONNX_TRIED

    if _ORI_ONNX_SESSION is None:
        if _ORI_ONNX_TRIED:
            return None
        _ORI_ONNX_TRIED = True
        try:
            import onnxruntime as ort
        except ImportError:
            return None
        model_path = _orientation_onnx_model_path()
        if model_path is None:
            return None
        try:
            avail = list(ort.get_available_providers())
            providers = [p for p in ("DmlExecutionProvider", "CoreMLExecutionProvider", "CPUExecutionProvider") if p in avail]
            if not providers:
                providers = ["CPUExecutionProvider"]
            _ORI_ONNX_SESSION = ort.InferenceSession(str(model_path), providers=providers)
        except Exception:
            _ORI_ONNX_SESSION = None
            return None

    try:
        import numpy as np

        rgb = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB) if gray.ndim == 2 else gray[:, :, :3]
        resized = cv2.resize(rgb, (224, 224), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        tensor = ((resized - mean) / std).transpose(2, 0, 1)[None, :, :, :]

        inp_name = _ORI_ONNX_SESSION.get_inputs()[0].name
        outputs = _ORI_ONNX_SESSION.run(None, {inp_name: tensor})
        scores = np.asarray(outputs[0], dtype=np.float64).reshape(-1)
        if scores.size != 4 or not np.all(np.isfinite(scores)):
            return None
        # Some ONNX exports include the final Softmax. Applying it twice caps
        # even a certain prediction below 0.48 and disables auto-rotation.
        if np.all(scores >= 0) and np.all(scores <= 1) and np.isclose(scores.sum(), 1.0, atol=1e-5):
            probs = scores / scores.sum()
        else:
            probs = np.exp(scores - float(np.max(scores)))
            probs = probs / float(np.sum(probs))
        best_idx = int(np.argmax(probs))
        if float(probs[best_idx]) < 0.75:
            return None
        # Clase PP-LCNet_x1_0_doc_ori: 0=0°, 1=90°, 2=180°, 3=270° (orientarea curentă)
        # Rotația CW de corecție: (360 - detected) % 360
        detected_deg = best_idx * 90
        return (360 - detected_deg) % 360
    except Exception:
        return None


def _auto_rotate(gray, cv2, *, return_transform=False):
    """Detectează rotația paginii (0/90/180/270°): ONNX PP-LCNet rapid → fallback Tesseract OSD."""
    if _AUTO_ROTATE_DISABLED:
        return _geometry_result(gray, return_transform)

    rot_map = {
        90: cv2.ROTATE_90_CLOCKWISE,
        180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE,
    }

    def apply_rotation(degrees):
        h, w = gray.shape[:2]
        return _geometry_result(
            cv2.rotate(gray, rot_map[degrees]), return_transform,
            matrix_for_rotation(w, h, degrees),
        )

    # 1. Clasificator neural ONNX (PP-LCNet_x1_0_doc_ori, ~15ms, ~99% acuratețe) dacă e instalat
    onnx_rot = _detect_orientation_onnx(gray, cv2)
    if onnx_rot is not None:
        if onnx_rot == 0:
            return _geometry_result(gray, return_transform)
        if onnx_rot in rot_map:
            return apply_rotation(onnx_rot)

    # 2. Fallback: Tesseract OSD
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return _geometry_result(gray, return_transform)

    pil = Image.fromarray(gray)
    # Downscale la max 1600px înălțime doar pentru OSD — ~30% mai rapid pe 300 DPI
    # păstrând încrederea ridicată a Tesseract OSD.
    if pil.height > 1600:
        scale = 1600.0 / float(pil.height)
        pil_osd = pil.resize((max(1, int(pil.width * scale)), 1600))
    else:
        pil_osd = pil
    try:
        osd = pytesseract.image_to_osd(pil_osd, config="--psm 0", output_type=pytesseract.Output.DICT)
    except Exception:
        return _geometry_result(gray, return_transform)

    try:
        conf = float(osd.get("orientation_conf", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    if conf < _OSD_MIN_CONFIDENCE:
        return _geometry_result(gray, return_transform)

    rotate = int(osd.get("rotate", 0)) % 360
    if rotate == 0:
        return _geometry_result(gray, return_transform)
    if rotate not in rot_map:
        return _geometry_result(gray, return_transform)
    return apply_rotation(rotate)


def _hough_rotation_angle(gray, cv2) -> float | None:
    """Detect page rotation angle from horizontal lines."""
    import numpy as np
    try:
        edges = cv2.Canny(gray, 50, 150)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=100,
                                minLineLength=gray.shape[1] * 0.15,
                                maxLineGap=20)
        if lines is None or len(lines) < 3:
            return None
        angles = []
        for line in lines:
            x1, y1, x2, y2 = line[0]
            angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
            angle = angle % 180
            if angle > 90:
                angle -= 180
            if abs(angle) < 30:
                angles.append(angle)
        if len(angles) < 3:
            return None
        med = np.median(angles)
        if abs(med) < 0.5:
            return None
        return round(float(med), 1)
    except Exception:
        return None


def opencv_available() -> bool:
    """Runtime-check pentru a semnala UI-ul dacă preprocessing-ul e activabil."""
    try:
        import cv2
        return True
    except ImportError:
        return False


# ── Detecție tabele prin morfologie OpenCV ─────────────────────────────

from dataclasses import dataclass


@dataclass
class TableRegion:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h, "confidence": self.confidence}


@dataclass
class FigureRegion:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h, "confidence": self.confidence}


@dataclass
class ColumnRegion:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h, "confidence": self.confidence}


def detect_column_regions(
    img: "PILImage.Image",
    min_columns: int = 2,
    max_columns: int = 4,
) -> list[ColumnRegion]:
    """Detect likely text columns from text-line blocks.

    Monitorul Oficial pages often have centered titles/page furniture that
    bridge the center. We connect characters into line-like blocks, ignore
    full-width furniture, then look for balanced body-column clusters.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.array(img.convert("L"))
    height, width = arr.shape[:2]
    if width < 200 or height < 200:
        return []
    try:
        _threshold, binary = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    except Exception:
        return []

    table_regions = []
    try:
        table_regions = detect_table_regions(img, min_confidence=0.55)
    except Exception:
        table_regions = []
    if table_regions:
        pad_x = max(4, int(width * 0.006))
        pad_y = max(4, int(height * 0.006))
        for region in table_regions:
            x0 = max(0, int(region.x) - pad_x)
            y0 = max(0, int(region.y) - pad_y)
            x1 = min(width, int(region.x + region.w) + pad_x)
            y1 = min(height, int(region.y + region.h) + pad_y)
            if x1 > x0 and y1 > y0:
                binary[y0:y1, x0:x1] = 0

    line_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (max(18, int(width * 0.022)), max(2, int(height * 0.0025))),
    )
    line_mask = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, line_kernel, iterations=1)
    line_mask = cv2.dilate(
        line_mask,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, width // 450), 1)),
        iterations=1,
    )
    contours, _hier = cv2.findContours(line_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        x_c, y_c, w_c, h_c = cv2.boundingRect(cnt)
        if y_c < height * 0.07 or y_c > height * 0.96:
            continue
        if w_c < width * 0.045 or w_c > width * 0.70:
            continue
        if h_c < max(2, height * 0.0015) or h_c > height * 0.065:
            continue
        boxes.append((int(x_c), int(y_c), int(w_c), int(h_c)))

    if min_columns <= 2 <= max_columns and boxes:
        def _line_groups(items: list[tuple[int, int, int, int]]) -> list[list[tuple[int, int, int, int]]]:
            if not items:
                return []
            sorted_items = sorted(items, key=lambda item: (item[1], item[0]))
            heights = sorted(max(1, item[3]) for item in sorted_items)
            median_h = heights[len(heights) // 2] if heights else 8
            gap_limit = max(54, int(height * 0.045), int(median_h * 6))
            groups: list[list[tuple[int, int, int, int]]] = []
            current_bottom = -1
            for item in sorted_items:
                top = item[1]
                bottom = item[1] + item[3]
                if not groups or top - current_bottom > gap_limit:
                    groups.append([item])
                else:
                    groups[-1].append(item)
                current_bottom = max(current_bottom, bottom)
            return groups

        def _bounds(items: list[tuple[int, int, int, int]], side: str) -> tuple[int, int, int, int]:
                xs = [b[0] for b in items]
                x2s = [b[0] + b[2] for b in items]
                if side == "left":
                    x0 = int(np.percentile(xs, 5))
                    x1 = int(np.percentile(x2s, 90))
                else:
                    x0 = int(np.percentile(xs, 10))
                    x1 = int(np.percentile(x2s, 95))
                y0 = min(b[1] for b in items)
                y1 = max(b[1] + b[3] for b in items)
                return x0, y0, x1, y1

        detected_columns: list[ColumnRegion] = []
        for group in _line_groups(boxes):
            if len(group) < 8:
                continue
            left_boxes = [
                b for b in group
                if (b[0] + b[2] / 2.0) < width * 0.48 and (b[0] + b[2]) < width * 0.58
            ]
            right_boxes = [
                b for b in group
                if (b[0] + b[2] / 2.0) > width * 0.52 and b[0] > width * 0.40
            ]

            min_lines = max(4, int(len(group) * 0.18))
            if len(left_boxes) < min_lines or len(right_boxes) < min_lines:
                continue
            lx0, ly0, lx1, ly1 = _bounds(left_boxes, "left")
            rx0, ry0, rx1, ry1 = _bounds(right_boxes, "right")
            left_width = lx1 - lx0
            right_width = rx1 - rx0
            gutter = rx0 - lx1
            body_y0 = min(ly0, ry0)
            body_y1 = max(ly1, ry1)
            if (
                left_width >= width * 0.16
                and right_width >= width * 0.16
                and gutter >= width * 0.015
                and (body_y1 - body_y0) >= height * 0.12
            ):
                pad_x = max(4, int(width * 0.008))
                pad_y = max(4, int(height * 0.008))
                y0 = max(0, body_y0 - pad_y)
                y1 = min(height - 1, body_y1 + pad_y)
                detected_columns.extend([
                    ColumnRegion(
                        x=max(0, lx0 - pad_x),
                        y=y0,
                        w=max(1, min(width, lx1 + pad_x) - max(0, lx0 - pad_x)),
                        h=max(1, y1 - y0 + 1),
                        confidence=0.82,
                    ),
                    ColumnRegion(
                        x=max(0, rx0 - pad_x),
                        y=y0,
                        w=max(1, min(width, rx1 + pad_x) - max(0, rx0 - pad_x)),
                        h=max(1, y1 - y0 + 1),
                        confidence=0.82,
                    ),
                ])
        if detected_columns:
            return detected_columns

    projection = (binary > 0).sum(axis=0).astype("float32")
    kernel_size = max(9, int(width * 0.018))
    if kernel_size % 2 == 0:
        kernel_size += 1
    kernel = np.ones(kernel_size, dtype="float32") / float(kernel_size)
    smooth = np.convolve(projection, kernel, mode="same")
    threshold = max(3.0, float(np.max(smooth)) * 0.08)
    active = smooth > threshold

    raw_segments: list[tuple[int, int]] = []
    start = None
    for idx, is_active in enumerate(active):
        if is_active and start is None:
            start = idx
        elif not is_active and start is not None:
            raw_segments.append((start, idx - 1))
            start = None
    if start is not None:
        raw_segments.append((start, width - 1))
    if not raw_segments:
        return []

    merge_gap = max(20, int(width * 0.055))
    segments: list[list[int]] = []
    for left, right in raw_segments:
        if not segments or left - segments[-1][1] > merge_gap:
            segments.append([left, right])
        else:
            segments[-1][1] = right

    min_width = max(40, int(width * 0.12))
    segments = [seg for seg in segments if seg[1] - seg[0] + 1 >= min_width]
    if not (min_columns <= len(segments) <= max_columns):
        return []

    row_projection = (binary > 0).sum(axis=1)
    rows = np.where(row_projection > max(3, int(width * 0.01)))[0]
    if rows.size:
        y0 = int(max(0, rows[0] - height * 0.01))
        y1 = int(min(height - 1, rows[-1] + height * 0.01))
    else:
        y0, y1 = 0, height - 1

    return [
        ColumnRegion(
            x=max(0, int(left)),
            y=y0,
            w=min(width - int(left), max(1, int(right - left + 1))),
            h=max(1, y1 - y0 + 1),
            confidence=0.75,
        )
        for left, right in segments
    ]


def detect_figure_regions(
    img: "PILImage.Image",
    min_area_ratio: float = 0.008,
    min_confidence: float = 0.4,
) -> list[FigureRegion]:
    """Detectează figuri/imagini/diagrame prin analiza blocurilor non-text.

    Abordare:
      1. Binarizare + morphological close (conectează textul în blocuri)
      2. findContours → extrage blocurile mari
      3. Filtrare: blocuri care NU au pattern de text (aspect ratio, densitate)
         sunt clasificate ca figuri.
      4. Exclude regiunile deja detectate ca tabele (dacă se dorește).

    Returnează lista de FigureRegion, sortate Y apoi X.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.array(img.convert("L"))
    h, w = arr.shape[:2]
    if h < 100 or w < 100:
        return []

    # Binarizare inversă (text = alb)
    binary = cv2.adaptiveThreshold(
        arr, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 15, 8,
    )

    # Închidere morfologică: conectăm textul în blocuri
    # Kernel orizontal + vertical pentru a uni liniile de text
    h_close = max(8, w // 60)
    v_close = max(4, h // 80)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_close, v_close))
    closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

    # Contururi = blocuri de conținut
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []

    min_area = int(w * h * max(0.002, min(0.03, min_area_ratio)))
    regions: list[FigureRegion] = []

    for cnt in contours:
        x_c, y_c, w_c, h_c = cv2.boundingRect(cnt)
        area = w_c * h_c
        if area < min_area:
            continue

        aspect = w_c / max(1, h_c)
        area_ratio = area / max(1, w * h)
        touches_page_margin = (
            x_c <= w * 0.03
            or y_c <= h * 0.03
            or (x_c + w_c) >= w * 0.97
            or (y_c + h_c) >= h * 0.97
        )
        page_like = (
            area_ratio > 0.55
            or (w_c > w * 0.82 and h_c > h * 0.55)
            or (touches_page_margin and area_ratio > 0.35 and w_c > w * 0.65 and h_c > h * 0.40)
        )
        if page_like:
            continue

        # Verificăm densitatea de pixeli în regiune — textul are ~5-20%,
        # figurile/pozele au de obicei > 25% sau < 2%
        roi = binary[y_c:y_c + h_c, x_c:x_c + w_c]
        density = float(np.count_nonzero(roi)) / max(1, roi.size)
        row_has_ink = (roi > 0).sum(axis=1) > max(5, w_c * 0.01)
        text_rows = 0
        in_row = False
        for has_ink in row_has_ink:
            if bool(has_ink) and not in_row:
                text_rows += 1
                in_row = True
            elif not bool(has_ink):
                in_row = False
        if 0.02 < density < 0.55 and text_rows >= 4:
            continue  # probabil bloc de text, nu figură
        if w_c > w * 0.55 and text_rows >= 8:
            continue  # pagină/coloană scanată cu multe linii, nu figură
        if aspect > 2.8 and h_c < h * 0.25 and 0.015 < density < 0.60:
            continue  # header/paragraf lat, nu figură

        confidence = min(1.0, 0.4 + area_ratio / 0.3)
        if confidence < min_confidence:
            continue

        regions.append(FigureRegion(
            x=int(x_c), y=int(y_c),
            w=int(w_c), h=int(h_c),
            confidence=round(confidence, 2),
        ))

    regions.sort(key=lambda r: (r.y, r.x))

    # Elimină duplicate (regiuni care se suprapun > 70%)
    filtered: list[FigureRegion] = []
    for r in regions:
        duplicate = False
        for f in filtered:
            ix = max(r.x, f.x)
            iy = max(r.y, f.y)
            iw = min(r.x + r.w, f.x + f.w) - ix
            ih = min(r.y + r.h, f.y + f.h) - iy
            if iw > 0 and ih > 0:
                overlap = (iw * ih) / min(r.w * r.h, f.w * f.h)
                if overlap > 0.7:
                    duplicate = True
                    break
        if not duplicate:
            filtered.append(r)

    filtered = [
        r for r in filtered
        if not (
            (r.w * r.h) > w * h * 0.45
            and r.w > w * 0.65
            and r.h > h * 0.45
            and (
                r.x <= w * 0.04
                or r.y <= h * 0.04
                or (r.x + r.w) >= w * 0.96
                or (r.y + r.h) >= h * 0.96
            )
        )
    ]

    return filtered


@dataclass
class StampRegion:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h, "confidence": self.confidence}


def detect_stamp_regions(
    img: "PILImage.Image",
    min_area_ratio: float = 0.002,
    min_saturation: int = 80,
) -> list[StampRegion]:
    """Detectează ștampile și scris de mână prin analiza saturației și contururilor.

    Ștampilele sunt de obicei roșii/albastre, au saturație mare și formă
    circulară sau dreptunghiulară. Scrisul de mână are stroke-uri neregulate.

    Abordare:
      1. Convert RGB → HSV, extragem zonele cu saturație mare (ștampile colorate)
      2. Pentru ștampile negre/alb-negru: folosim contururi neregulate
      3. findContours + filtrare după formă (circularitate, arie)
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.array(img.convert("RGB"))
    h, w = arr.shape[:2]
    if h < 100 or w < 100:
        return []

    # Metoda 1: zone cu saturație mare (ștampile colorate)
    hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
    saturation = hsv[:, :, 1]
    _, high_sat = cv2.threshold(saturation, min_saturation, 255, cv2.THRESH_BINARY)

    # Metoda 2: zone cu contrast mare și formă compactă (ștampile negre)
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY_INV, 15, 8)

    # Combinăm: zone saturate SAU zone cu densitate anormală
    combined = cv2.bitwise_or(high_sat, binary)

    # Închidere morfologică pentru a uni fragmentele
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    closed = cv2.morphologyEx(combined, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []

    min_area = int(w * h * max(0.001, min(0.01, min_area_ratio)))
    regions: list[StampRegion] = []

    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < min_area:
            continue

        x_c, y_c, w_c, h_c = cv2.boundingRect(cnt)
        aspect = w_c / max(1, h_c)

        # Ștampilele sunt relativ compacte (nu linii subțiri)
        if aspect > 5 or aspect < 0.2:
            continue

        # Verificăm dacă regiunea are saturație mare (ștampilă colorată)
        roi_sat = saturation[y_c:y_c + h_c, x_c:x_c + w_c]
        mean_sat = float(np.mean(roi_sat))

        # Verificăm circularitatea (ștampilele rotunde)
        peri = cv2.arcLength(cnt, True)
        if peri > 0:
            circularity = 4 * np.pi * area / (peri * peri)
        else:
            circularity = 0

        confidence = 0.0
        if mean_sat > 50:
            confidence += 0.5  # ștampilă colorată
        if circularity > 0.3 and area < w * h * 0.3:
            confidence += 0.3  # formă compactă
        if area < w * h * 0.15:
            confidence += 0.2  # nu e prea mare

        if confidence < 0.4:
            continue

        regions.append(StampRegion(
            x=int(x_c), y=int(y_c),
            w=int(w_c), h=int(h_c),
            confidence=round(min(1.0, confidence), 2),
        ))

    regions.sort(key=lambda r: (r.y, r.x))
    return regions


def remove_stamps(
    img: "PILImage.Image",
    stamp_regions: list[StampRegion],
    fill_color: int = 255,
) -> "PILImage.Image":
    """Remove stamp ink while retaining black text beneath colored stamps."""
    if not stamp_regions:
        return img
    try:
        import numpy as np
    except ImportError:
        return img

    arr = np.array(img.convert("RGB"))
    for r in stamp_regions:
        x1 = max(0, r.x - 2)
        y1 = max(0, r.y - 2)
        x2 = min(arr.shape[1], r.x + r.w + 2)
        y2 = min(arr.shape[0], r.y + r.h + 2)
        roi = arr[y1:y2, x1:x2]
        if roi.size == 0:
            continue
        high = roi.max(axis=2).astype(float)
        low = roi.min(axis=2).astype(float)
        colored = (high - low > 45) & (high > 45)
        if np.count_nonzero(colored) / colored.size >= 0.02:
            roi[colored] = fill_color
        else:
            roi[:] = fill_color
    from PIL import Image
    result = Image.fromarray(arr)
    result.info.update(img.info)
    return result


def _rect_overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(ax, bx)
    iy = max(ay, by)
    ix2 = min(ax + aw, bx + bw)
    iy2 = min(ay + ah, by + bh)
    if ix2 <= ix or iy2 <= iy:
        return 0.0
    inter = (ix2 - ix) * (iy2 - iy)
    return inter / max(1, min(aw * ah, bw * bh))


def detect_table_regions(
    img: "PILImage.Image",
    min_area_ratio: float = 0.005,
    min_confidence: float = 0.5,
) -> list[TableRegion]:
    """Detectează regiuni de tabel prin analiză morfologică.

    Prinde atât tabele cu grilă completă, cât și tabele tip Monitorul Oficial
    delimitate doar de linii orizontale lungi.

    Pipeline:
      1. Grayscale + adaptive threshold → binary
      2. Kernel orizontal lat → extrage liniile orizontale
      3. Kernel vertical înalt → extrage liniile verticale
      4. OR între cele două măști → linii de tabel
      5. Pentru tabele fără verticale, grupează linii orizontale lungi
      6. Filtrare după arie și număr de linii → elimină zgomotul
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.array(img.convert("L"))
    h, w = arr.shape[:2]
    if h < 100 or w < 100:
        return []

    # Binarizare
    binary = cv2.adaptiveThreshold(
        arr, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 15, 8,
    )

    # Kernel dinamic: 2-5% din dimensiunea imaginii
    h_kernel_len = max(10, w // 30)
    v_kernel_len = max(10, h // 30)

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_kernel_len, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_kernel_len))

    # Extragem liniile orizontale și verticale
    h_lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, h_kernel)
    v_lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, v_kernel)

    # Închidem golurile din linii
    h_lines = cv2.morphologyEx(h_lines, cv2.MORPH_CLOSE, h_kernel)
    v_lines = cv2.morphologyEx(v_lines, cv2.MORPH_CLOSE, v_kernel)

    # Masca de linii, nu doar intersecții. Intersecțiile singure sunt prea
    # rare și ratează tabelele istorice cu linii orizontale dar fără verticale.
    line_mask = cv2.bitwise_or(h_lines, v_lines)
    connect_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (max(3, w // 220), max(3, h // 220)),
    )
    line_mask = cv2.dilate(line_mask, connect_kernel, iterations=1)

    # Contururi = regiuni de tabel
    contours, _ = cv2.findContours(line_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = int(w * h * max(0.001, min(0.05, min_area_ratio)))
    regions: list[TableRegion] = []

    def _expand_bbox_with_following_text(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
        """Extend header-rule table boxes downward over aligned body rows."""
        rw = max(1, x1 - x0)
        try:
            text_kernel = cv2.getStructuringElement(
                cv2.MORPH_RECT,
                (max(10, int(rw * 0.035)), max(2, int(h * 0.002))),
            )
            text_mask = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, text_kernel, iterations=1)
            text_contours, _ = cv2.findContours(text_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        except Exception:
            return x0, y0, x1, y1
        margin_x = max(8, int(w * 0.015))
        min_line_w = max(10, int(rw * 0.025))
        line_boxes: list[tuple[int, int, int, int]] = []
        for cnt in text_contours:
            bx, by, bw, bh = cv2.boundingRect(cnt)
            if by < y1 - max(6, int(h * 0.004)) or by > h * 0.97:
                continue
            if bw < min_line_w or bh < 2 or bh > h * 0.05:
                continue
            overlap = min(bx + bw, x1 + margin_x) - max(bx, x0 - margin_x)
            if overlap <= max(4, min(bw, rw) * 0.20):
                continue
            line_boxes.append((int(bx), int(by), int(bw), int(bh)))
        if not line_boxes:
            return x0, y0, x1, y1
        line_boxes.sort(key=lambda box: (box[1], box[0]))
        gap_limit = max(58, int(h * 0.045))
        current_bottom = y1
        collected: list[tuple[int, int, int, int]] = []
        for bx, by, bw, bh in line_boxes:
            gap = by - current_bottom
            if gap > gap_limit:
                if len(collected) >= 2:
                    break
                continue
            collected.append((bx, by, bw, bh))
            current_bottom = max(current_bottom, by + bh)
        if not collected:
            return x0, y0, x1, y1
        pad_y = max(6, int(h * 0.008))
        pad_x = max(4, int(w * 0.004))
        x0 = max(0, min(x0, min(bx for bx, _by, _bw, _bh in collected) - pad_x))
        x1 = min(w, max(x1, max(bx + bw for bx, _by, bw, _bh in collected) + pad_x))
        y1 = min(h, max(y1, max(by + bh for _bx, by, _bw, bh in collected) + pad_y))
        return x0, y0, x1, y1

    for cnt in contours:
        x_c, y_c, w_c, h_c = cv2.boundingRect(cnt)
        area = w_c * h_c
        if area < min_area:
            continue
        # Tabelele sunt mai late decât înalte, cu aspect ratio rezonabil
        aspect = w_c / max(1, h_c)
        if aspect < 1.2 or aspect > 15:
            continue
        # Eliminăm dungi subțiri (linii individuale, nu regiuni de tabel)
        if w_c < w * 0.05 or h_c < h * 0.03:
            continue

        roi_h = h_lines[y_c:y_c + h_c, x_c:x_c + w_c]
        roi_v = v_lines[y_c:y_c + h_c, x_c:x_c + w_c]
        roi_intersections = cv2.bitwise_and(roi_h, roi_v)

        h_contours, _ = cv2.findContours(roi_h, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        v_contours, _ = cv2.findContours(roi_v, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        i_contours, _ = cv2.findContours(roi_intersections, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        horizontal_count = 0
        for h_cnt in h_contours:
            _hx, _hy, hw, hh = cv2.boundingRect(h_cnt)
            if hw >= max(20, int(w_c * 0.45)) and hh <= max(12, int(h_c * 0.12)):
                horizontal_count += 1
        vertical_count = 0
        for v_cnt in v_contours:
            _vx, _vy, vw, vh = cv2.boundingRect(v_cnt)
            if vh >= max(20, int(h_c * 0.35)) and vw <= max(12, int(w_c * 0.12)):
                vertical_count += 1
        intersection_count = 0
        for i_cnt in i_contours:
            _ix, _iy, iw, ih = cv2.boundingRect(i_cnt)
            if iw >= 1 and ih >= 1:
                intersection_count += 1

        has_grid = horizontal_count >= 2 and vertical_count >= 2 and intersection_count >= 4
        has_horizontal_table = horizontal_count >= 3 and w_c >= w * 0.35 and h_c >= h * 0.06
        if not has_grid and not has_horizontal_table:
            continue

        confidence = min(
            1.0,
            0.35
            + min(horizontal_count, 8) * 0.055
            + min(vertical_count, 8) * 0.055
            + min(intersection_count, 16) * 0.012,
        )
        if confidence < min_confidence:
            continue

        regions.append(TableRegion(
            x=int(x_c), y=int(y_c),
            w=int(w_c), h=int(h_c),
            confidence=round(confidence, 2),
        ))

    # Tabelele din Monitorul Oficial au des linii orizontale lungi și deloc
    # verticale. Dacă masca de contururi le vede ca linii separate, reconstruim
    # regiunea din grupuri de linii orizontale.
    h_contours, _ = cv2.findContours(h_lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h_segments: list[tuple[int, int, int, int]] = []
    for cnt in h_contours:
        x_c, y_c, w_c, h_c = cv2.boundingRect(cnt)
        if w_c >= w * 0.35 and h_c <= max(10, h * 0.012):
            h_segments.append((int(x_c), int(y_c), int(w_c), int(h_c)))
    h_segments.sort(key=lambda item: (item[1], item[0]))
    groups: list[list[tuple[int, int, int, int]]] = []
    for seg in h_segments:
        if not groups:
            groups.append([seg])
            continue
        prev = groups[-1][-1]
        vertical_gap = seg[1] - (prev[1] + prev[3])
        same_band = vertical_gap <= max(140, int(h * 0.12))
        horizontal_overlap = min(seg[0] + seg[2], prev[0] + prev[2]) - max(seg[0], prev[0])
        if same_band and horizontal_overlap > min(seg[2], prev[2]) * 0.45:
            groups[-1].append(seg)
        else:
            groups.append([seg])
    for group in groups:
        if len(group) < 2:
            continue
        xs = [seg[0] for seg in group]
        ys = [seg[1] for seg in group]
        x2s = [seg[0] + seg[2] for seg in group]
        y2s = [seg[1] + seg[3] for seg in group]
        x0 = max(0, min(xs) - max(3, w // 300))
        y0 = max(0, min(ys) - max(3, h // 300))
        x1 = min(w, max(x2s) + max(3, w // 300))
        y1 = min(h, max(y2s) + max(3, h // 120))
        x0, y0, x1, y1 = _expand_bbox_with_following_text(x0, y0, x1, y1)
        rw, rh = x1 - x0, y1 - y0
        if rw * rh < min_area or rw < w * 0.35 or rh < h * 0.05:
            continue
        if any(_rect_overlap_ratio((x0, y0, rw, rh), (r.x, r.y, r.w, r.h)) > 0.55 for r in regions):
            continue
        regions.append(TableRegion(
            x=int(x0),
            y=int(y0),
            w=int(rw),
            h=int(rh),
            confidence=0.72,
        ))

    # Sortăm de sus în jos, stânga la dreapta
    regions.sort(key=lambda r: (r.y, r.x))
    return regions


def preprocess_and_detect_tables(
    img: "PILImage.Image",
    deskew: bool = True,
    binarize: bool = True,
    denoise: bool = True,
    auto_rotate: bool = True,
    auto_crop: bool = False,
    remove_punch_holes: bool = False,
    denoise_level: str | int = "light",
    denoise_method: str = "auto",
    binarize_method: str = "adaptive",
    adaptive_block_size: int = 31,
    adaptive_c: int = 15,
    clahe: bool = False,
    clahe_clip_limit: float = 2.0,
    sharpen: bool = False,
    sharpen_strength: float = 1.0,
    illum_norm: bool = False,
    morph_open: bool = False,
    morph_open_kernel: int = 2,
    morph_repair: bool = False,
    morph_repair_kernel: int = 2,
    upscale: float = 1.0,
    detect_tables: bool = False,
    table_min_area_ratio: float = 0.005,
    detect_figures: bool = False,
    figure_min_area_ratio: float = 0.008,
    detect_stamps: bool = False,
    remove_stamps_flag: bool = False,
    apply_filters: bool = True,
) -> "tuple[PILImage.Image, list[TableRegion], list[FigureRegion], list[StampRegion]]":
    """Preprocessing complet + detecție opțională de tabele, figuri și ștampile.

    Returnează (imagine_procesată, regiuni_tabel, regiuni_figură, regiuni_ștampilă).
    Detecția rulează pe imaginea binarizată ÎNAINTE de upscale
    (coordonatele regiunilor sunt scalate după).
    """
    # Color evidence must be inspected before grayscale/binarization destroys it.
    source_stamps = detect_stamp_regions(img) if detect_stamps or remove_stamps_flag else []
    filter_input = remove_stamps(img, source_stamps) if remove_stamps_flag and source_stamps else img
    if not apply_filters:
        upscale = 1.0
    # Rulează preprocessing-ul standard (fără upscale)
    processed = preprocess_for_ocr(
        filter_input,
        deskew=deskew,
        binarize=binarize,
        denoise=denoise,
        auto_rotate=auto_rotate,
        auto_crop=auto_crop,
        remove_punch_holes=remove_punch_holes,
        denoise_level=denoise_level,
        denoise_method=denoise_method,
        binarize_method=binarize_method,
        adaptive_block_size=adaptive_block_size,
        adaptive_c=adaptive_c,
        clahe=clahe,
        clahe_clip_limit=clahe_clip_limit,
        sharpen=sharpen,
        sharpen_strength=sharpen_strength,
        illum_norm=illum_norm,
        morph_open=morph_open,
        morph_open_kernel=morph_open_kernel,
        morph_repair=morph_repair,
        morph_repair_kernel=morph_repair_kernel,
        upscale=1.0,  # amânăm upscale-ul după detecția de tabele
    ) if apply_filters else filter_input.copy()
    if filter_input is not img:
        filter_input.close()

    # Detecție tabele + figuri + ștampile pe imaginea procesată
    table_regions: list[TableRegion] = []
    figure_regions: list[FigureRegion] = []
    stamp_regions: list[StampRegion] = []
    if detect_tables:
        table_regions = detect_table_regions(processed, min_area_ratio=table_min_area_ratio)
    if detect_figures:
        figure_regions = detect_figure_regions(processed, min_area_ratio=figure_min_area_ratio)
    if source_stamps:
        import math
        from .geometry import invert_matrix, transform_bbox
        _, original_matrix = image_geometry(img)
        _, processed_matrix = image_geometry(processed)
        operation = compose_matrices(processed_matrix, invert_matrix(original_matrix))
        for region in source_stamps:
            x, y, w, h = transform_bbox((region.x, region.y, region.w, region.h), operation, processed.size)
            if w > 0 and h > 0:
                stamp_regions.append(StampRegion(math.floor(x), math.floor(y),
                    math.ceil(x + w) - math.floor(x), math.ceil(y + h) - math.floor(y), region.confidence))

    # Upscale final
    if upscale != 1.0:
        try:
            s = float(upscale)
        except (TypeError, ValueError):
            s = 1.0
        s = max(1.0, min(3.0, s))
        try:
            import cv2
            import numpy as np
            from PIL import Image
        except ImportError:
            s = 1.0
        if s > 1.0:
            arr = np.array(processed)
            h, w = arr.shape[:2]
            arr = cv2.resize(arr, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC)
            image_info = processed.info.copy()
            source_size, source_to_image = image_geometry(processed)
            processed = Image.fromarray(arr)
            processed.info.update(image_info)
            sx, sy = processed.width / w, processed.height / h
            processed.info["batchocr_source_size"] = list(source_size)
            processed.info["batchocr_source_to_image"] = compose_matrices(
                [[sx, 0, 0], [0, sy, 0], [0, 0, 1]], source_to_image,
            )
            import math
            for r in [*table_regions, *figure_regions, *stamp_regions]:
                right, bottom = math.ceil((r.x + r.w) * sx), math.ceil((r.y + r.h) * sy)
                r.x, r.y = math.floor(r.x * sx), math.floor(r.y * sy)
                r.w, r.h = right - r.x, bottom - r.y

    return processed, table_regions, figure_regions, stamp_regions
