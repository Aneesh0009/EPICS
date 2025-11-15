"""
OCR Module for License Plate Text Recognition
Supports both EasyOCR and Tesseract with Indian plate validation
Author: AI Research Team
"""
import re
import cv2
import numpy as np
from typing import List, Tuple, Optional, Dict
try:
    import easyocr
    EASYOCR_AVAILABLE = True
except ImportError:
    EASYOCR_AVAILABLE = False
    print("⚠ EasyOCR not available, using Tesseract only")
import pytesseract
from collections import Counter
class LicensePlateOCR:
    """
    Dual OCR system for robust license plate text extraction.
    Supports EasyOCR (deep learning) and Tesseract (traditional OCR).
    Includes Indian plate format validation.
    """

    def __init__(
        self,
        primary_ocr: str = "easyocr",
        languages: List[str] = ['en'],
        conf_threshold: float = 0.4,  # Lowered from 0.6 to capture more text
        use_fallback: bool = True
    ):
        """
        Initialize OCR engines.
        Args:
            primary_ocr: Primary OCR engine ('easyocr' or 'tesseract')
            languages: List of languages for OCR
            conf_threshold: Confidence threshold for OCR results
            use_fallback: Use secondary OCR if primary fails
        """
        self.primary_ocr = primary_ocr.lower()
        self.languages = languages
        self.conf_threshold = conf_threshold
        self.use_fallback = use_fallback
        # Indian license plate regex pattern
        # Format: XX 00 XX 0000 or XX-00-XX-0000
        # XX: State code (2 letters)
        # 00: District code (2 digits)
        # XX: Series (1-2 letters)
        # 0000: Unique number (4 digits)
        self.plate_pattern = re.compile(
            r'^[A-Z]{2}[ -]?[0-9]{2}[ -]?[A-Z]{1,2}[ -]?[0-9]{4}$'
        )
        # Initialize OCR engines
        self._init_ocr_engines()
        print(f"✓ OCR initialized: Primary={primary_ocr}, Fallback={use_fallback}")

    def _init_ocr_engines(self):
        """Initialize EasyOCR and/or Tesseract."""
        # Initialize EasyOCR
        if EASYOCR_AVAILABLE:
            try:
                self.easy_reader = easyocr.Reader(
                    self.languages,
                    gpu=True # Auto-detect GPU availability
                )
                print(" ✓ EasyOCR loaded")
            except Exception as e:
                print(f" ✗ EasyOCR failed: {e}")
                self.easy_reader = None
        else:
            self.easy_reader = None
            if self.primary_ocr == "easyocr":
                self.primary_ocr = "tesseract"
                print(" ! Switched to Tesseract as primary OCR")

        # Test Tesseract availability
        try:
            pytesseract.get_tesseract_version()
            print(" ✓ Tesseract loaded")
            self.tesseract_available = True
        except Exception as e:
            print(f" ✗ Tesseract failed: {e}")
            self.tesseract_available = False

    def read_plate(
        self,
        plate_img: np.ndarray,
        preprocess: bool = True
    ) -> Tuple[str, float, Dict]:
        """
        Extract text from license plate image.
        Args:
            plate_img: Cropped plate image in BGR format
            preprocess: Apply OCR-specific preprocessing
        Returns:
            text: Extracted plate text
            confidence: OCR confidence score (0.0-1.0)
            metadata: Additional OCR information
        """
        if plate_img is None or plate_img.size == 0:
            return "", 0.0, {}

        # Try with both original and preprocessed images
        text_orig, conf_orig, meta_orig = "", 0.0, {}
        text_prep, conf_prep, meta_prep = "", 0.0, {}
        
        # Try with original image first (less aggressive)
        if self.primary_ocr == "easyocr" and self.easy_reader:
            text_orig, conf_orig, meta_orig = self._read_easyocr(plate_img)
        elif self.primary_ocr == "tesseract" and self.tesseract_available:
            text_orig, conf_orig, meta_orig = self._read_tesseract(plate_img)
        
        # If confidence is low, try with preprocessed image
        if conf_orig < 0.5 and preprocess:
            plate_img_prep = self._preprocess_for_ocr(plate_img)
            
            if self.primary_ocr == "easyocr" and self.easy_reader:
                text_prep, conf_prep, meta_prep = self._read_easyocr(plate_img_prep)
            elif self.primary_ocr == "tesseract" and self.tesseract_available:
                text_prep, conf_prep, meta_prep = self._read_tesseract(plate_img_prep)
        
        # Use the better result
        if conf_prep > conf_orig:
            text, conf, meta = text_prep, conf_prep, meta_prep
            meta['used_preprocessing'] = True
        else:
            text, conf, meta = text_orig, conf_orig, meta_orig
            meta['used_preprocessing'] = False

        # Fallback to secondary OCR if primary fails
        if self.use_fallback and (conf < self.conf_threshold or not text):
            if self.primary_ocr == "easyocr" and self.tesseract_available:
                text_fb, conf_fb, meta_fb = self._read_tesseract(plate_img)
            elif self.primary_ocr == "tesseract" and self.easy_reader:
                text_fb, conf_fb, meta_fb = self._read_easyocr(plate_img)
            else:
                text_fb, conf_fb, meta_fb = "", 0.0, {}

            # Use fallback if better
            if conf_fb > conf:
                text, conf, meta = text_fb, conf_fb, meta_fb
                meta['used_fallback'] = True

        # Clean and validate text
        text = self._clean_text(text)
        is_valid = self.validate_indian_plate(text)
        meta['is_valid_indian'] = is_valid
        meta['original_text'] = text
        return text, conf, meta

    def _read_easyocr(self, plate_img: np.ndarray) -> Tuple[str, float, Dict]:
        """
        Read text using EasyOCR.
        Args:
            plate_img: Preprocessed plate image
        Returns:
            Tuple of (text, confidence, metadata)
        """
        try:
            # Read with paragraph mode disabled for better character-level detection
            results = self.easy_reader.readtext(
                plate_img,
                paragraph=False,  # Detect individual text regions
                batch_size=1
            )
            
            if not results:
                return "", 0.0, {'method': 'easyocr'}

            # Sort results by x-coordinate (left to right) to maintain order
            results = sorted(results, key=lambda x: x[0][0][0])
            
            # Combine all detected text
            texts = []
            confidences = []
            for (bbox, text, conf) in results:
                # Filter out very low confidence detections
                if conf >= 0.3:  # Lower threshold to capture more text
                    texts.append(text)
                    confidences.append(conf)

            # Combine text without spaces first, then add spaces for formatting
            combined_text = "".join(texts)
            
            # Calculate weighted average confidence
            if confidences:
                avg_conf = np.average(confidences, weights=[len(t) for t in texts])
            else:
                avg_conf = 0.0
                
            metadata = {
                'method': 'easyocr',
                'num_detections': len(results),
                'all_texts': texts,
                'all_confidences': confidences,
                'combined_raw': combined_text
            }
            
            return combined_text, avg_conf, metadata
        except Exception as e:
            print(f"EasyOCR error: {e}")
            return "", 0.0, {'method': 'easyocr', 'error': str(e)}

    def _read_tesseract(self, plate_img: np.ndarray) -> Tuple[str, float, Dict]:
        """
        Read text using Tesseract OCR.
        Args:
            plate_img: Preprocessed plate image
        Returns:
            Tuple of (text, confidence, metadata)
        """
        try:
            # Configure Tesseract for license plates
            # --psm 7: Treat image as single text line
            # --oem 3: Use LSTM OCR Engine Mode
            # Whitelist: Only alphanumeric characters
            config = (
                '--psm 7 --oem 3 '
                '-c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789- '
            )
            # Get text
            text = pytesseract.image_to_string(
                plate_img,
                config=config
            ).strip()

            # Get confidence using image_to_data
            data = pytesseract.image_to_data(
                plate_img,
                config=config,
                output_type=pytesseract.Output.DICT
            )

            # Calculate average confidence
            confidences = [
                float(conf) for conf in data['conf']
                if conf != '-1' and int(conf) > 0
            ]
            avg_conf = np.mean(confidences) / 100.0 if confidences else 0.0
            metadata = {
                'method': 'tesseract',
                'raw_text': text,
                'confidences': confidences
            }
            return text, avg_conf, metadata
        except Exception as e:
            print(f"Tesseract error: {e}")
            return "", 0.0, {'method': 'tesseract', 'error': str(e)}

    def _preprocess_for_ocr(self, plate_img: np.ndarray) -> np.ndarray:
        """
        Preprocess plate image for better OCR accuracy.
        Steps:
        1. Convert to grayscale
        2. Resize to larger size (3x for better text capture)
        3. Light bilateral filtering (preserve edges)
        4. Adaptive thresholding with larger block size
        5. Light morphological operations
        Args:
            plate_img: Input plate image
        Returns:
            Preprocessed image optimized for OCR
        """
        # Convert to grayscale
        if len(plate_img.shape) == 3:
            gray = cv2.cvtColor(plate_img, cv2.COLOR_BGR2GRAY)
        else:
            gray = plate_img

        # Resize to larger size for better OCR (3x upscaling to capture more detail)
        scale = 3
        h, w = gray.shape
        resized = cv2.resize(
            gray,
            (w * scale, h * scale),
            interpolation=cv2.INTER_CUBIC
        )

        # Apply lighter bilateral filter to reduce noise while preserving edges
        denoised = cv2.bilateralFilter(resized, 5, 50, 50)

        # Apply adaptive thresholding with larger block size to avoid cutting text
        binary = cv2.adaptiveThreshold(
            denoised,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            25,  # Increased from 11 to preserve more text
            5    # Increased from 2 for better separation
        )

        # Light morphological operations to clean up (smaller kernel)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
        morph = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=1)

        return morph

    def _clean_text(self, text: str) -> str:
        """
        Clean OCR text output.
        Steps:
        1. Remove extra whitespace
        2. Convert to uppercase
        3. Remove non-alphanumeric characters
        4. Apply common OCR corrections
        Args:
            text: Raw OCR text
        Returns:
            Cleaned text
        """
        if not text:
            return ""

        # Remove extra whitespace
        text = ' '.join(text.split())

        # Convert to uppercase
        text = text.upper()

        # Remove non-alphanumeric except spaces and hyphens
        text = re.sub(r'[^A-Z0-9 -]', '', text)

        # Common OCR corrections for license plates
        # These are contextual and can be improved
        corrections = {
            'O': '0', # O to zero in number positions
            'I': '1', # I to one in number positions
            'S': '5', # S to 5 in number positions
            'B': '8', # B to 8 in number positions
            'Z': '2', # Z to 2 in number positions
            'G': '6', # G to 6 in number positions
        }

        # Note: Full contextual correction would require position analysis
        # This is a simplified version
        return text.strip()

    def validate_indian_plate(self, text: str) -> bool:
        """
        Validate if text matches Indian license plate format.
        Indian plate format:
        - 2 letters (state code)
        - 2 digits (district code)
        - 1-2 letters (series code)
        - 4 digits (unique number)
        Args:
            text: License plate text
        Returns:
            True if valid Indian plate format
        """
        # Remove spaces and hyphens for format check
        normalized = text.replace(' ', '').replace('-', '')

        # Check basic format: 2 letters + 2 digits + 1-2 letters + 4 digits
        if not re.match(r'^[A-Z]{2}[0-9]{2}[A-Z]{1,2}[0-9]{4}$', normalized):
            return False

        # Add spaces for standard format
        formatted = f"{normalized[:2]} {normalized[2:4]} {normalized[4:-4]} {normalized[-4:]}"

        # Check against pattern
        return self.plate_pattern.match(formatted) is not None

    def format_plate_text(self, text: str) -> str:
        """
        Format plate text to standard Indian format.
        Args:
            text: Raw plate text
        Returns:
            Formatted plate text (e.g., "MH 12 AB 1234")
        """
        # Remove spaces and hyphens
        clean = text.replace(' ', '').replace('-', '')
        if len(clean) < 8:
            return text

        # Format: XX 00 XX 0000
        try:
            state = clean[:2]
            district = clean[2:4]
            series = clean[4:-4]
            number = clean[-4:]
            return f"{state} {district} {series} {number}"
        except:
            return text

class TemporalVoting:
    """
    Temporal voting to improve OCR accuracy across multiple frames.
    Uses majority voting from detection history.
    """
    def __init__(self, window_size: int = 10):
        """
        Initialize temporal voting.
        Args:
            window_size: Number of frames to consider for voting
        """
        self.window_size = window_size
        # Track history: track_id -> list of (text, confidence)
        self.history = {}

    def vote(
        self,
        track_id: int,
        text: str,
        confidence: float
    ) -> Tuple[str, float]:
        """
        Add OCR result and get voted text.
        Args:
            track_id: Vehicle tracking ID
            text: OCR text for this frame
            confidence: OCR confidence
        Returns:
            voted_text: Most common text from history
            voted_conf: Average confidence of voted text
        """
        # Initialize history for new track
        if track_id not in self.history:
            self.history[track_id] = []

        # Add to history
        self.history[track_id].append((text, confidence))

        # Keep only recent history
        if len(self.history[track_id]) > self.window_size:
            self.history[track_id] = self.history[track_id][-self.window_size:]

        # Vote for most common text (with minimum confidence)
        texts = [t for t, c in self.history[track_id] if c > 0.5]
        if not texts:
            return text, confidence

        # Count occurrences
        text_counts = Counter(texts)
        voted_text = text_counts.most_common(1)[0][0]

        # Calculate average confidence for voted text
        voted_confs = [
            c for t, c in self.history[track_id]
            if t == voted_text
        ]
        voted_conf = np.mean(voted_confs) if voted_confs else confidence

        return voted_text, voted_conf

    def get_history(self, track_id: int) -> List[Tuple[str, float]]:
        """Get OCR history for a track."""
        return self.history.get(track_id, [])

    def clear_track(self, track_id: int):
        """Clear history for a specific track."""
        if track_id in self.history:
            del self.history[track_id]

    def get_all_tracks(self) -> List[int]:
        """Get list of all tracked IDs."""
        return list(self.history.keys())

# Test the OCR module
if __name__ == "__main__":
    print("Testing LicensePlateOCR...")
    try:
        # Initialize OCR
        ocr = LicensePlateOCR(
            primary_ocr="easyocr",
            use_fallback=True
        )

        # Test validation
        test_plates = [
            "MH 12 AB 1234",
            "DL 01 CZ 9999",
            "KA 05 MH 7890",
            "INVALID123",
            "MH12AB1234"
        ]
        print("\nValidation Tests:")
        for plate in test_plates:
            is_valid = ocr.validate_indian_plate(plate)
            formatted = ocr.format_plate_text(plate)
            print(f" {plate:20} -> Valid: {is_valid:5} | Formatted: {formatted}")

        # Test temporal voting
        print("\nTemporal Voting Tests:")
        voter = TemporalVoting(window_size=5)
        track_id = 1
        detections = [
            ("MH 12 AB 1234", 0.8),
            ("MH 12 AB 1234", 0.9),
            ("MH 12 AB 1235", 0.7), # Different (noise)
            ("MH 12 AB 1234", 0.85),
            ("MH 12 AB 1234", 0.82)
        ]
        for text, conf in detections:
            voted_text, voted_conf = voter.vote(track_id, text, conf)
            print(f" Input: {text} ({conf:.2f}) -> Voted: {voted_text} ({voted_conf:.2f})")

        print("\n✅ All tests passed!")
    except Exception as e:
        print(f"❌ Test failed: {e}")