"""
Detection Service
Handles video processing, frame detection, and result management
"""
import cv2
import numpy as np
import time
from pathlib import Path
import sys
from typing import List, Dict, Tuple, Optional
from collections import defaultdict
from datetime import datetime

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from core.detector import LicensePlateDetector
from core.preprocess import NightPreprocessor
from core.ocr import LicensePlateOCR
from core.postprocess import PlateTextCleaner
from core.tracking import VehicleTracker
from database.detection_repository import DetectionRepository
import re


class DetectionService:
    """Service layer for detection operations."""
    
    def __init__(self):
        """Initialize detection service."""
        self.detector = None
        self.preprocessor = None
        self.ocr_engine = None
        self.text_cleaner = None
        self.tracker = None
        self.detection_repo = DetectionRepository()
        
        # Session management - prevent duplicate detections
        self.session_cache = defaultdict(set)  # session_id -> set of plate_texts
        self.track_detections = defaultdict(dict)  # Store best detection per track
        self.frame_count = 0
        
        # Confidence thresholds for better filtering
        self.min_confidence_threshold = 0.4  # Minimum combined confidence (detection * OCR)
        self.min_ocr_confidence = 0.5  # Minimum OCR confidence alone
        
    def load_models(self, config: Dict) -> bool:
        """
        Load all detection models with given configuration.
        
        Args:
            config: Detection configuration dictionary
            
        Returns:
            bool: True if models loaded successfully
        """
        try:
            print("🔄 Loading detection models...")
            
            # Initialize detector
            model_path = config.get('model_path', 'models/yolov9c.pt')
            conf_threshold = config.get('confidence_threshold', 0.5)
            iou_threshold = config.get('iou_threshold', 0.45)
            device = config.get('device', 'cpu')
            
            self.detector = LicensePlateDetector(
                model_path=model_path,
                conf_threshold=conf_threshold,
                iou_threshold=iou_threshold,
                device=device
            )
            
            # Initialize preprocessor
            self.preprocessor = NightPreprocessor()
            
            # Initialize OCR
            ocr_engine = config.get('ocr_engine', 'easyocr')
            self.ocr_engine = LicensePlateOCR(primary_ocr=ocr_engine)
            
            # Initialize text cleaner
            self.text_cleaner = PlateTextCleaner()
            
            # Initialize tracker
            self.tracker = VehicleTracker()
            
            print("✅ All models loaded successfully!")
            return True
            
        except Exception as e:
            print(f"❌ Failed to load models: {e}")
            return False
    
    def process_frame(
        self,
        frame: np.ndarray,
        config: Dict,
        user_id: str,
        username: str,
        session_id: str
    ) -> Tuple[np.ndarray, List[Dict]]:
        """
        Process a single frame for license plate detection.
        
        Args:
            frame: Input frame (BGR format)
            config: Detection configuration
            user_id: User ID
            username: Username
            session_id: Session ID
            
        Returns:
            Tuple of (annotated_frame, detection_results)
        """
        try:
            self.frame_count += 1
            results = []
            
            # Preprocessing
            if config.get('enable_preprocessing', True):
                # Update preprocessor settings from config
                if hasattr(self.preprocessor, 'enable_clahe'):
                    self.preprocessor.enable_clahe = config.get('enable_clahe', True)
                    self.preprocessor.clip_limit = config.get('clip_limit', 2.0)
                    self.preprocessor.enable_denoise = config.get('enable_denoise', True)
                    self.preprocessor.enable_exposure = config.get('enable_exposure', True)
                
                processed_frame = self.preprocessor.process(frame)
            else:
                processed_frame = frame.copy()
            
            # Detection - returns (boxes, confidences, crops)
            boxes, confidences, crops = self.detector.detect(processed_frame, return_crops=True)
            
            # Process each detection
            for bbox, confidence, plate_crop in zip(boxes, confidences, crops):
                # Crop plate region (already provided by detector)
                x1, y1, x2, y2 = map(int, bbox)
                
                if plate_crop.size == 0:
                    continue
                
                # OCR on plate - returns (text, confidence, metadata)
                plate_text, ocr_confidence, ocr_metadata = self.ocr_engine.read_plate(plate_crop)
                plate_text = plate_text.strip()
                
                if not plate_text:
                    continue
                
                # Skip if OCR confidence is too low
                if ocr_confidence < self.min_ocr_confidence:
                    continue
                
                # Validate and clean plate text
                cleaned_text = self.text_cleaner.clean(plate_text)
                is_valid = self._validate_indian_plate(cleaned_text)
                
                # Skip invalid plates
                if not is_valid:
                    continue
                
                # Calculate combined confidence
                combined_confidence = float(confidence * ocr_confidence)
                
                # Skip low confidence detections
                if combined_confidence < self.min_confidence_threshold:
                    continue
                
                # Track object
                track_id = None
                if self.tracker and boxes:
                    # VehicleTracker.update expects lists of boxes and confidences
                    track_ids, _ = self.tracker.update(
                        boxes=[bbox],
                        confidences=[confidence]
                    )
                    if track_ids and len(track_ids) > 0:
                        track_id = track_ids[0]
                
                # Store detection for this track (for best selection)
                # Create unique key for this vehicle in this session
                if track_id:
                    track_key = f"track_{track_id}"
                else:
                    # Use bbox center for non-tracked detections
                    track_key = f"bbox_{(x1+x2)//2}_{(y1+y2)//2}"
                
                # Get session-specific tracking
                session_tracks = self.track_detections[session_id]
                
                # Check if we already have a detection for this vehicle
                if track_key in session_tracks:
                    existing_conf = session_tracks[track_key]['confidence']
                    existing_text = session_tracks[track_key]['text']
                    
                    # If same plate text, only update if confidence is better
                    if existing_text == cleaned_text and combined_confidence <= existing_conf:
                        continue  # Skip, we have a better detection
                
                # Check if this plate number was already detected (different vehicle)
                if cleaned_text in self.session_cache[session_id]:
                    continue  # Skip duplicate plate number
                
                # Save to database (only high confidence, valid plates)
                detection_id = self.detection_repo.save_detection(
                    user_id=user_id,
                    username=username,
                    plate_text=cleaned_text,
                    confidence=combined_confidence,
                    cropped_plate=plate_crop,
                    bbox=[int(x) for x in bbox],
                    track_id=track_id if track_id else -1,
                    frame_number=self.frame_count,
                    is_valid=is_valid,
                    session_id=session_id
                )
                
                # Store best detection for this vehicle
                session_tracks[track_key] = {
                    'text': cleaned_text,
                    'confidence': combined_confidence
                }
                
                # Add to session cache
                self.session_cache[session_id].add(cleaned_text)
                
                # Prepare result
                result = {
                    '_id': detection_id if detection_id else '',
                    'text': cleaned_text,
                    'confidence': combined_confidence,
                    'box': [int(x) for x in bbox],  # Ensure list of ints
                    'is_valid': is_valid,
                    'track_id': track_id
                }
                results.append(result)
                
                # Draw on frame (x1,y1,x2,y2 already extracted above)
                color = (0, 255, 0) if is_valid else (0, 255, 255)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                
                label = f"{cleaned_text} ({combined_confidence*100:.1f}%)"
                cv2.putText(frame, label, (x1, y1 - 10), 
                           cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
                
                if track_id:
                    cv2.putText(frame, f"ID: {track_id}", (x1, y2 + 20),
                               cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 2)
            
            return frame, results
            
        except Exception as e:
            print(f"❌ Frame processing error: {e}")
            return frame, []
    
    def process_video(
        self,
        video_path: str,
        config: Dict,
        user_id: str,
        username: str,
        session_id: str
    ) -> Tuple[List[Dict], Dict]:
        """
        Process entire video file.
        
        Args:
            video_path: Path to video file
            config: Detection configuration
            user_id: User ID
            username: Username
            session_id: Session ID
            
        Returns:
            Tuple of (detection_results, statistics)
        """
        try:
            cap = cv2.VideoCapture(video_path)
            
            if not cap.isOpened():
                raise ValueError(f"Failed to open video: {video_path}")
            
            # Load models if not loaded
            if not self.detector:
                self.load_models(config)
            
            # Reset session
            self.reset_session(session_id)
            
            all_results = []
            frame_idx = 0
            start_time = time.time()
            
            fps = int(cap.get(cv2.CAP_PROP_FPS))
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            
            print(f"🎥 Processing video: {total_frames} frames @ {fps} FPS")
            
            while cap.isOpened():
                ret, frame = cap.read()
                if not ret:
                    break
                
                frame_idx += 1
                
                # Process every Nth frame for efficiency
                skip_frames = config.get('skip_frames', 5)
                if frame_idx % skip_frames != 0:
                    continue
                
                # Process frame
                _, results = self.process_frame(
                    frame=frame,
                    config=config,
                    user_id=user_id,
                    username=username,
                    session_id=session_id
                )
                
                all_results.extend(results)
                
                if frame_idx % 100 == 0:
                    print(f"  Processed {frame_idx}/{total_frames} frames...")
            
            cap.release()
            
            elapsed_time = time.time() - start_time
            
            # Compile statistics
            stats = {
                'total_frames': total_frames,
                'processed_frames': frame_idx // skip_frames,
                'detections': len(all_results),
                'unique_plates': len(self.session_cache[session_id]),
                'processing_time': elapsed_time,
                'fps': frame_idx / elapsed_time if elapsed_time > 0 else 0
            }
            
            print(f"✅ Video processed: {len(all_results)} detections in {elapsed_time:.2f}s")
            
            return all_results, stats
            
        except Exception as e:
            print(f"❌ Video processing error: {e}")
            raise
    
    def reset_session(self, session_id: str):
        """Clear session cache and tracking data."""
        if session_id in self.session_cache:
            self.session_cache[session_id].clear()
        # Clear track detections for this session
        if session_id in self.track_detections:
            self.track_detections[session_id].clear()
        self.frame_count = 0
        
        if self.tracker:
            self.tracker.reset()
    
    def get_frame_count(self) -> int:
        """Get current frame count."""
        return self.frame_count
    
    def _validate_indian_plate(self, plate_text: str) -> bool:
        """
        Validate if plate text matches Indian license plate format.
        
        Common formats:
        - XX00XX0000 (e.g., MH12AB1234)
        - XX00X0000 (e.g., DL8C1234)
        - XX00XX000 (older format)
        
        Returns:
            bool: True if valid Indian plate format
        """
        if not plate_text or len(plate_text) < 8:
            return False
        
        # Remove spaces and convert to uppercase
        plate = plate_text.upper().replace(' ', '').replace('-', '')
        
        # Indian plate patterns
        patterns = [
            r'^[A-Z]{2}\d{2}[A-Z]{1,2}\d{4}$',  # Standard: MH12AB1234
            r'^[A-Z]{2}\d{2}[A-Z]\d{4}$',       # Single letter: DL8C1234
            r'^[A-Z]{2}\d{2}[A-Z]{2}\d{3}$',    # Older: MH12AB123
        ]
        
        for pattern in patterns:
            if re.match(pattern, plate):
                return True
        
        return False
