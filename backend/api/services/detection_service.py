"""
Detection Service
Handles video processing, frame detection, and result management
"""
import cv2
import numpy as np
import time
import base64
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
from core.postprocess import PlateTextCleaner, TemporalVoter, ConfidenceFilter, ResultAggregator
from core.tracking import VehicleTracker
from core.utils import draw_text_with_background, FPSCounter, save_crop_image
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
        
        # Postprocessing components
        self.temporal_voter = TemporalVoter(
            window_size=10,
            confidence_threshold=0.30,
            vote_threshold=0.40
        )
        self.confidence_filter = ConfidenceFilter(
            min_detection_conf=0.10,
            min_ocr_conf=0.30,
            min_plate_width=60,
            min_plate_height=20,
            aspect_ratio_range=(2.0, 6.0)
        )
        self.result_aggregator = ResultAggregator()
        
        # Session management - prevent duplicate detections
        self.session_cache = defaultdict(set)  # session_id -> set of plate_texts
        self.track_detections = defaultdict(dict)  # Store best detection per track
        self.track_ocr_history = defaultdict(list)  # Store OCR history per track for voting
        self.frame_count = 0
        
        # Manual Review Buffer - stores top 2-3 best crops per track for low-confidence plates
        # Structure: {session_id: {track_id: [(yolo_conf, ocr_conf, crop, bbox, frame_num)]}}
        self.manual_review_buffer = defaultdict(lambda: defaultdict(list))
        self.max_crops_per_track = 3  # Keep only top 3 best quality crops
        self.manual_review_conf_threshold = 0.10  # Save crops with OCR conf < 10%
        
        # Preview Buffer - stores top 2 successfully detected plates for validation display
        # Structure: {session_id: [{plate_text, confidence, crop_path, bbox, track_id, frame_num}]}
        self.preview_buffer = defaultdict(list)
        self.max_preview_plates = 2  # Show only top 2 plates for validation
        
        # Confidence thresholds - validation based on OCR confidence, NOT YOLO
        self.min_confidence_threshold = 0.10  # Very low - let OCR decide
        self.min_ocr_confidence = 0.30  # EasyOCR threshold (production standard)
        
        # Control flags
        self.auto_save_to_db = False  # Don't auto-save to DB, wait for user confirmation
        
        # Performance monitoring
        self.fps_counter = FPSCounter(window_size=30)
        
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
            self.preprocessor = NightPreprocessor(
                enable_clahe=True,
                clip_limit=3.0,  # Increased from default 2.0 for more contrast
                enable_denoise=True,
                enable_exposure=True,
                gamma=1.3  # Slightly brighter for dark plates
            )
            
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
            
            # Comprehensive Frame Preprocessing Pipeline
            if config.get('enable_preprocessing', True):
                # Update preprocessor settings from config
                if hasattr(self.preprocessor, 'enable_clahe'):
                    self.preprocessor.enable_clahe = config.get('enable_clahe', True)
                    self.preprocessor.clip_limit = config.get('clip_limit', 3.0)
                    self.preprocessor.enable_denoise = config.get('enable_denoise', True)
                    self.preprocessor.enable_exposure = config.get('enable_exposure', True)
                    self.preprocessor.gamma = config.get('gamma', 1.3)
                
                # Full preprocessing: exposure → denoise → CLAHE
                processed_frame = self.preprocessor.process(frame)
                
                # Optional: Apply additional enhancements for difficult lighting
                if config.get('enable_white_balance', False):
                    processed_frame = self.preprocessor.auto_white_balance(processed_frame)
                
                if config.get('enable_sharpening', False):
                    processed_frame = self.preprocessor.sharpen(processed_frame, strength=0.5)
            else:
                processed_frame = frame.copy()
            
            # Detection - returns (boxes, confidences, crops)
            boxes, confidences, crops = self.detector.detect(processed_frame, return_crops=True)
            
            # Process each detection
            for bbox, confidence, plate_crop in zip(boxes, confidences, crops):
                # Extract coordinates
                x1, y1, x2, y2 = map(int, bbox)
                
                # Apply confidence filtering (quality checks)
                passes_filter, reason = self.confidence_filter.filter_detection(
                    bbox=bbox,
                    detection_conf=confidence
                )
                
                if not passes_filter:
                    # print(f"  Filtered out: {reason}")  # Uncomment for debugging
                    continue
                
                # Skip empty crops
                if plate_crop.size == 0:
                    continue
                
                # OCR on plate - returns (text, confidence, metadata)
                plate_text, ocr_confidence, ocr_metadata = self.ocr_engine.read_plate(plate_crop)
                plate_text = plate_text.strip()
                
                # Debug: Log raw OCR output
                if plate_text:
                    print(f"  Raw OCR: '{plate_text}' (conf={ocr_confidence:.2f})")
                
                # Track object first (for manual review buffer even if OCR fails)
                track_id = None
                if self.tracker and boxes:
                    # VehicleTracker.update expects lists of boxes and confidences
                    track_ids, _ = self.tracker.update(
                        boxes=[bbox],
                        confidences=[confidence]
                    )
                    if track_ids and len(track_ids) > 0:
                        track_id = track_ids[0]
                
                # MANUAL REVIEW: Save crops with OCR confidence < 10% for human validation
                # These are YOLO detections that OCR cannot read reliably
                if ocr_confidence < self.manual_review_conf_threshold:
                    self._add_to_manual_review_buffer(
                        session_id=session_id,
                        track_id=track_id,
                        yolo_conf=confidence,
                        ocr_conf=ocr_confidence,
                        crop=plate_crop,
                        bbox=bbox,
                        frame_num=self.frame_count
                    )
                    print(f"  → Added to manual review buffer (Track {track_id}, OCR conf={ocr_confidence:.2f})")
                
                if not plate_text:
                    continue
                
                # Skip if OCR confidence is too low (production: 0.30 threshold)
                if ocr_confidence < self.min_ocr_confidence:
                    print(f"  Skipped: Low OCR confidence {ocr_confidence:.2f}")
                    continue
                
                # Validate and clean plate text
                cleaned_text = self.text_cleaner.clean(plate_text)
                
                # Debug: Log cleaned output
                if cleaned_text != plate_text:
                    print(f"  Cleaned: '{plate_text}' → '{cleaned_text}'")
                
                is_valid = self._validate_indian_plate(cleaned_text)
                
                # Skip invalid plates
                if not is_valid:
                    print(f"  Skipped: Invalid format '{cleaned_text}'")
                    continue
                
                # Use OCR confidence as primary metric (production ANPR)
                # YOLO confidence is informational only
                final_confidence = float(ocr_confidence)
                
                # Add to OCR history for temporal voting
                if track_id and track_id != -1:
                    self.track_ocr_history[track_id].append({
                        'text': cleaned_text,
                        'confidence': final_confidence,
                        'bbox': bbox,
                        'crop': plate_crop,
                        'frame': self.frame_count
                    })
                    
                    # Use TemporalVoter for production-grade consensus
                    voted_text_tv, voted_conf_tv, is_stable = self.temporal_voter.add_detection(
                        track_id=track_id,
                        text=cleaned_text,
                        confidence=final_confidence,
                        frame_number=self.frame_count
                    )
                    
                    # Perform temporal voting - get consensus
                    voted_result = self._vote_on_plate(track_id)
                    if not voted_result:
                        continue  # Not enough data yet, skip for now
                    
                    voted_text = voted_result['text']
                    voted_conf = voted_result['confidence']
                    voted_bbox = voted_result['bbox']
                    voted_crop = voted_result['crop']
                    
                    # Debug: Log consensus voting
                    if 'fuzzy_corrected' in voted_result:
                        print(f"  Consensus [Track {track_id}]: '{voted_text}' (fuzzy corrected, conf={voted_conf:.2f})")
                    else:
                        print(f"  Consensus [Track {track_id}]: '{voted_text}' (conf={voted_conf:.2f}, votes={voted_result.get('vote_count', 0)}/{voted_result.get('total_readings', 0)})")
                    
                    # Check if we already saved this track
                    track_key = f"track_{track_id}"
                    session_tracks = self.track_detections[session_id]
                    
                    if track_key in session_tracks:
                        # Already saved this track, skip
                        continue
                    
                    # Update with voted result
                    cleaned_text = voted_text
                    final_confidence = voted_conf
                    bbox = voted_bbox
                    plate_crop = voted_crop
                else:
                    # No tracking, use original detection
                    track_key = f"bbox_{(x1+x2)//2}_{(y1+y2)//2}"
                    session_tracks = self.track_detections.get(session_id, {})
                    
                    if track_key in session_tracks:
                        existing_conf = session_tracks[track_key]['confidence']
                        if final_confidence <= existing_conf:
                            continue

                # Allow same plate number to be detected multiple times if from different positions
                # Only skip if same track_key (same vehicle)
                # Removed overly aggressive session-level duplicate filtering
                
                # Save crop image for record keeping
                crop_path = None
                if config.get('save_crops', False):
                    try:
                        crop_path = save_crop_image(
                            crop=plate_crop,
                            output_dir=f"data/crops/{session_id}",
                            plate_text=cleaned_text,
                            track_id=track_id if track_id else -1
                        )
                    except Exception as e:
                        print(f"  Warning: Failed to save crop: {e}")
                
                # Add to result aggregator for statistics
                self.result_aggregator.add_result(
                    track_id=track_id if track_id else -1,
                    text=cleaned_text,
                    confidence=final_confidence,
                    bbox=bbox,
                    frame_number=self.frame_count,
                    metadata={'crop_path': crop_path} if crop_path else None
                )
                
                # Add to preview buffer instead of directly saving to database
                # Save crop and add to validation preview (top 2 plates)
                preview_crop_path = self._add_to_preview_buffer(
                    session_id=session_id,
                    plate_text=cleaned_text,
                    confidence=final_confidence,
                    crop=plate_crop,
                    bbox=bbox,
                    track_id=track_id if track_id else -1,
                    frame_num=self.frame_count
                )
                
                # Only save to database if auto_save_to_db is enabled
                detection_id = None
                if self.auto_save_to_db:
                    detection_id = self.detection_repo.save_detection(
                        user_id=user_id,
                        username=username,
                        plate_text=cleaned_text,
                        confidence=final_confidence,
                        cropped_plate=plate_crop,
                        bbox=[int(x) for x in bbox],
                        track_id=track_id if track_id else -1,
                        frame_number=self.frame_count,
                        is_valid=is_valid,
                        session_id=session_id
                    )
                    print(f"✓ Saved detection: ID={detection_id}, Plate={cleaned_text}, Conf={final_confidence:.2f}, Track={track_id}")
                else:
                    # Store in preview for validation
                    print(f"📋 Preview detection: Plate={cleaned_text}, Conf={final_confidence:.2f}, Track={track_id}")
                
                # Store best detection for this vehicle
                session_tracks[track_key] = {
                    'text': cleaned_text,
                    'confidence': final_confidence
                }
                
                # Add to session cache
                self.session_cache[session_id].add(cleaned_text)
                
                # Prepare result
                result = {
                    '_id': detection_id if detection_id else '',
                    'text': cleaned_text,
                    'confidence': final_confidence,
                    'box': [int(x) for x in bbox],  # Ensure list of ints
                    'is_valid': is_valid,
                    'track_id': track_id
                }
                results.append(result)
                
                # Draw on frame with enhanced visualization
                color = (0, 255, 0) if is_valid else (0, 255, 255)
                cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                
                label = f"{cleaned_text} ({final_confidence*100:.1f}%)"
                # Use draw_text_with_background for better visibility
                frame = draw_text_with_background(
                    image=frame,
                    text=label,
                    position=(x1, max(15, y1 - 10)),
                    font_scale=0.6,
                    thickness=2,
                    text_color=color,
                    bg_color=(0, 0, 0),
                    padding=3
                )
                
                if track_id:
                    track_label = f"ID: {track_id}"
                    frame = draw_text_with_background(
                        image=frame,
                        text=track_label,
                        position=(x1, y2 + 20),
                        font_scale=0.5,
                        thickness=1,
                        text_color=(255, 0, 255),
                        bg_color=(0, 0, 0),
                        padding=2
                    )
            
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
            
            # Flush manual review crops to disk
            manual_review_stats = self._flush_manual_review_crops(session_id)
            
            # Get comprehensive statistics from all modules
            temporal_voter_stats = self.temporal_voter.get_statistics()
            aggregator_stats = self.result_aggregator.get_summary()
            
            # Compile statistics
            stats = {
                'total_frames': total_frames,
                'processed_frames': frame_idx // skip_frames,
                'detections': len(all_results),
                'unique_plates': len(self.session_cache[session_id]),
                'unique_vehicles': aggregator_stats.get('unique_vehicles', 0),
                'temporal_voter': temporal_voter_stats,
                'manual_review': manual_review_stats,
                'processing_time': elapsed_time,
                'fps': frame_idx / elapsed_time if elapsed_time > 0 else 0
            }
            
            print(f"✅ Video processed: {len(all_results)} detections in {elapsed_time:.2f}s")
            print(f"📊 Statistics: {aggregator_stats.get('unique_vehicles', 0)} vehicles, {len(self.session_cache[session_id])} unique plates")
            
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
        # Clear OCR history
        self.track_ocr_history.clear()
        # Clear manual review buffer
        if session_id in self.manual_review_buffer:
            self.manual_review_buffer[session_id].clear()
        self.frame_count = 0
        
        if self.tracker:
            self.tracker.reset()
    
    def _add_to_manual_review_buffer(
        self,
        session_id: str,
        track_id: int,
        yolo_conf: float,
        ocr_conf: float,
        crop: np.ndarray,
        bbox: List[int],
        frame_num: int
    ):
        """
        Add crop to manual review buffer, keeping only top N best quality crops per track.
        Sorted by: 1) YOLO confidence (higher = better quality detection)
                  2) OCR confidence (secondary sort)
        """
        if track_id is None or track_id == -1:
            return  # Skip untracked detections
        
        buffer = self.manual_review_buffer[session_id][track_id]
        
        # Add new crop
        buffer.append({
            'yolo_conf': yolo_conf,
            'ocr_conf': ocr_conf,
            'crop': crop.copy(),
            'bbox': bbox,
            'frame_num': frame_num
        })
        
        # Sort by YOLO confidence (primary), then OCR confidence (secondary)
        buffer.sort(key=lambda x: (-x['yolo_conf'], -x['ocr_conf']))
        
        # Keep only top N crops
        if len(buffer) > self.max_crops_per_track:
            self.manual_review_buffer[session_id][track_id] = buffer[:self.max_crops_per_track]
    
    def _add_to_preview_buffer(
        self,
        session_id: str,
        plate_text: str,
        confidence: float,
        crop: np.ndarray,
        bbox: List[int],
        track_id: int,
        frame_num: int
    ) -> Optional[str]:
        """
        Save crop to disk and add to preview buffer for validation display.
        Returns the saved crop file path.
        """
        try:
            # Save crop to data/crops/preview/{session_id}/
            crop_dir = Path('data/crops/preview') / session_id
            crop_dir.mkdir(parents=True, exist_ok=True)
            
            # Generate filename
            crop_filename = (
                f"track_{track_id:04d}_"
                f"{plate_text.replace(' ', '_')}_"
                f"conf{confidence:.3f}_"
                f"frame{frame_num:05d}.jpg"
            )
            crop_path = crop_dir / crop_filename
            
            # Save crop image
            cv2.imwrite(str(crop_path), crop)
            
            # Add to preview buffer (keep only top N plates)
            preview_item = {
                'plate_text': plate_text,
                'confidence': confidence,
                'crop_path': str(crop_path),
                'bbox': bbox,
                'track_id': track_id,
                'frame_num': frame_num
            }
            
            # Check if this track already exists in preview
            existing_idx = None
            for idx, item in enumerate(self.preview_buffer[session_id]):
                if item['track_id'] == track_id:
                    existing_idx = idx
                    break
            
            if existing_idx is not None:
                # Update if better confidence
                if confidence > self.preview_buffer[session_id][existing_idx]['confidence']:
                    self.preview_buffer[session_id][existing_idx] = preview_item
            else:
                # Add new entry
                self.preview_buffer[session_id].append(preview_item)
            
            # Sort by confidence and keep only top N
            self.preview_buffer[session_id].sort(key=lambda x: -x['confidence'])
            self.preview_buffer[session_id] = self.preview_buffer[session_id][:self.max_preview_plates]
            
            return str(crop_path)
            
        except Exception as e:
            print(f"  Warning: Failed to save preview crop: {e}")
            return None
    
    def get_preview_detections(self, session_id: str) -> List[Dict]:
        """
        Get preview detections for validation display.
        Returns top 2 plates with their best crop images.
        """
        previews = self.preview_buffer.get(session_id, [])
        
        # Convert crop paths to base64 for frontend display
        result = []
        for preview in previews:
            try:
                # Read crop image
                crop_path = Path(preview['crop_path'])
                if crop_path.exists():
                    crop_img = cv2.imread(str(crop_path))
                    _, buffer = cv2.imencode('.jpg', crop_img)
                    crop_base64 = base64.b64encode(buffer).decode('utf-8')
                    
                    result.append({
                        'plate_text': preview['plate_text'] if preview['plate_text'] else "Can't extract OCR",
                        'confidence': float(preview['confidence']),
                        'crop_base64': crop_base64,
                        'bbox': [int(x) for x in preview['bbox']],
                        'track_id': int(preview['track_id']),
                        'frame_num': int(preview['frame_num'])
                    })
            except Exception as e:
                print(f"  Warning: Failed to read preview crop: {e}")
                continue
        
        return result
    
    def get_manual_review_crops(self, session_id: str) -> List[Dict]:
        """
        Get manual review crops (OCR < 10%) for human validation display.
        Returns the best crop image from each track.
        """
        manual_review_dir = Path('data/crops/manual_review') / session_id
        
        if not manual_review_dir.exists():
            return []
        
        result = []
        
        # Iterate through track directories
        for track_dir in sorted(manual_review_dir.iterdir()):
            if not track_dir.is_dir() or not track_dir.name.startswith('track_'):
                continue
            
            # Extract track_id from directory name (e.g., track_0002 -> 2)
            try:
                track_id = int(track_dir.name.split('_')[1])
            except (IndexError, ValueError):
                continue
            
            # Find the best image (highest YOLO confidence)
            best_crop = None
            best_yolo_conf = 0.0
            best_filepath = None
            
            for img_file in sorted(track_dir.iterdir()):
                if not img_file.is_file() or not img_file.suffix.lower() in ['.jpg', '.jpeg', '.png']:
                    continue
                
                # Parse filename to extract confidences
                # Format: img_1_yolo0.850_ocr0.050_frame00123.jpg
                try:
                    parts = img_file.stem.split('_')
                    yolo_conf = float(parts[2].replace('yolo', ''))
                    ocr_conf = float(parts[3].replace('ocr', ''))
                    frame_num = int(parts[4].replace('frame', ''))
                    
                    if yolo_conf > best_yolo_conf:
                        best_yolo_conf = yolo_conf
                        best_filepath = img_file
                        best_crop = {
                            'yolo_conf': yolo_conf,
                            'ocr_conf': ocr_conf,
                            'frame_num': frame_num
                        }
                except (IndexError, ValueError) as e:
                    print(f"  Warning: Failed to parse filename {img_file.name}: {e}")
                    continue
            
            # Read and encode the best crop
            if best_crop and best_filepath:
                try:
                    crop_img = cv2.imread(str(best_filepath))
                    if crop_img is not None:
                        _, buffer = cv2.imencode('.jpg', crop_img)
                        crop_base64 = base64.b64encode(buffer).decode('utf-8')
                        
                        result.append({
                            'track_id': int(track_id),
                            'yolo_confidence': float(best_crop['yolo_conf']),
                            'ocr_confidence': float(best_crop['ocr_conf']),
                            'frame_num': int(best_crop['frame_num']),
                            'crop_base64': crop_base64,
                            'reason': 'Low OCR confidence (< 10%)',
                            'crop_path': str(best_filepath)
                        })
                except Exception as e:
                    print(f"  Warning: Failed to read manual review crop: {e}")
                    continue
        
        # Sort by YOLO confidence (best quality first)
        result.sort(key=lambda x: x['yolo_confidence'], reverse=True)
        
        return result
    
    def _flush_manual_review_crops(self, session_id: str) -> Dict:
        """
        Save all buffered manual review crops to disk for human validation.
        Returns statistics about saved crops.
        """
        if session_id not in self.manual_review_buffer:
            return {'total_tracks': 0, 'total_crops': 0}
        
        buffer = self.manual_review_buffer[session_id]
        manual_review_dir = Path('data/crops/manual_review') / session_id
        manual_review_dir.mkdir(parents=True, exist_ok=True)
        
        total_tracks = 0
        total_crops = 0
        
        for track_id, crops in buffer.items():
            if not crops:
                continue
            
            total_tracks += 1
            track_dir = manual_review_dir / f"track_{track_id:04d}"
            track_dir.mkdir(exist_ok=True)
            
            for idx, crop_data in enumerate(crops):
                filename = (
                    f"img_{idx+1}_"
                    f"yolo{crop_data['yolo_conf']:.3f}_"
                    f"ocr{crop_data['ocr_conf']:.3f}_"
                    f"frame{crop_data['frame_num']:05d}.jpg"
                )
                filepath = track_dir / filename
                
                try:
                    cv2.imwrite(str(filepath), crop_data['crop'])
                    total_crops += 1
                except Exception as e:
                    print(f"  Warning: Failed to save manual review crop: {e}")
        
        print(f"📁 Manual Review: Saved {total_crops} crops from {total_tracks} tracks to {manual_review_dir}")
        
        # Clear buffer after saving
        self.manual_review_buffer[session_id].clear()
        
        return {
            'total_tracks': total_tracks,
            'total_crops': total_crops,
            'review_dir': str(manual_review_dir)
        }
    
    def _vote_on_plate(self, track_id: int) -> Optional[Dict]:
        """
        Perform temporal voting on OCR history for a track with consensus and fuzzy matching.
        Production ANPR approach: aggregate confidences + fuzzy OCR correction.
        
        Args:
            track_id: Vehicle tracking ID
            
        Returns:
            Dict with voted result or None if not enough data
        """
        history = self.track_ocr_history.get(track_id, [])
        
        if not history:
            return None
        
        # Immediate accept if any single reading has very high confidence (0.60+) and valid format
        for reading in history:
            if reading['confidence'] >= 0.60 and self._validate_indian_plate(reading['text']):
                return reading
        
        # Need at least 3 readings for consensus
        if len(history) < 3:
            return None
        
        # Normalize texts and aggregate confidences
        from collections import Counter
        agg_conf = defaultdict(float)
        counts = defaultdict(int)
        
        for reading in history:
            text = reading['text']
            conf = reading['confidence']
            agg_conf[text] += conf
            counts[text] += 1
        
        # Get most common text
        if not agg_conf:
            return None
        
        best_text = max(agg_conf.items(), key=lambda x: x[1])[0]
        total_conf = agg_conf[best_text]
        frames_seen = len(history)
        
        # Consensus metric: average confidence per frame
        avg_conf = total_conf / frames_seen if frames_seen > 0 else 0.0
        
        # Check if valid format
        if self._validate_indian_plate(best_text):
            # Need 30% avg confidence OR appeared in 40% of frames
            vote_ratio = counts[best_text] / frames_seen
            if avg_conf >= 0.30 or vote_ratio >= 0.40:
                best_reading = max([r for r in history if r['text'] == best_text], 
                                 key=lambda x: x['confidence'])
                return {
                    'text': best_text,
                    'confidence': avg_conf,
                    'bbox': best_reading['bbox'],
                    'crop': best_reading['crop'],
                    'vote_count': counts[best_text],
                    'total_readings': frames_seen,
                    'vote_ratio': vote_ratio
                }
        
        # Fuzzy correction: try common OCR replacements
        fuzzy_text = self._apply_fuzzy_correction(best_text)
        if fuzzy_text != best_text and self._validate_indian_plate(fuzzy_text):
            best_reading = max([r for r in history if r['text'] == best_text], 
                             key=lambda x: x['confidence'])
            return {
                'text': fuzzy_text,
                'confidence': avg_conf,
                'bbox': best_reading['bbox'],
                'crop': best_reading['crop'],
                'vote_count': counts[best_text],
                'total_readings': frames_seen,
                'fuzzy_corrected': True
            }
        
        # Not enough consensus
        return None
    
    def _apply_fuzzy_correction(self, text: str) -> str:
        """Apply fuzzy OCR corrections for common character confusions."""
        if not text:
            return text
        
        # Common OCR confusions (production ANPR standard)
        replacements = str.maketrans({
            'O': '0', 'o': '0',
            'I': '1', 'l': '1',
            'Z': '2', 'z': '2',
            'S': '5', 's': '5',
            'B': '8', 'b': '8',
            'G': '6', 'g': '6'
        })
        
        return text.translate(replacements)
    
    def get_frame_count(self) -> int:
        """Get current frame count."""
        return self.frame_count
    
    def _validate_indian_plate(self, plate_text: str) -> bool:
        """
        Validate if plate text matches Indian license plate format.
        
        Supports all official Indian formats:
        - Standard: AP16AB1234, MH12DE1433
        - BH Series: 21BH45AA1234
        - Temporary: TR458963, TEMP5698741
        - Diplomat: CC123A456, CD45B789, UN67C890
        - Military: A12B3456
        - Old formats and variations
        
        Returns:
            bool: True if valid Indian plate format
        """
        if not plate_text or len(plate_text) < 4:
            return False
        
        # Remove spaces/hyphens and convert to uppercase
        plate = plate_text.upper().replace(' ', '').replace('-', '')
        
        # Comprehensive Indian plate patterns
        patterns = [
            # Standard format: XX00XX0000 (most common)
            r'^[A-Z]{2}\d{1,2}[A-Z]{1,3}\d{1,4}$',
            
            # BH Series (Bharat Series): 22BH96Q1234
            r'^\d{2}BH\d{2}[A-Z]{1,2}\d{4}$',
            
            # Temporary Registration: TR458963, TEMP5698741
            r'^(TR|TEMP|TEMPORARY)\d{4,7}$',
            
            # Diplomat plates: CC123A456, CD45B789, UN67C890
            r'^(CC|CD|UN)\d{1,3}[A-Z]?\d{3}$',
            
            # Military plates: A12B3456
            r'^[A-Z]\d{1,2}[A-Z]\d{4}$',
            
            # Old format without series: AP1234, DL4589
            r'^[A-Z]{2}\d{3,4}$',
        ]
        
        for pattern in patterns:
            if re.match(pattern, plate):
                return True
        
        return False
