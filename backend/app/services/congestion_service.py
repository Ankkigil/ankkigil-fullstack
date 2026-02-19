"""
혼잡도 서비스 (최종: 뱃지에도 시간 가중치 반영)
"""
import pandas as pd
import numpy as np
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple
from pathlib import Path
from app.schemas.route import CongestionLevel, Route, RouteSegment

class CongestionService:
    """혼잡도 서비스"""
    
    def __init__(self):
        self.congestion_df = self.load_congestion_data()
        if self.congestion_df is not None:
            print(f"📂 [데이터 로드 완료] 총 {len(self.congestion_df)}건")
    
    def load_congestion_data(self):
        try:
            csv_path = Path(__file__).parent.parent / "data" / "result.csv"
            if not csv_path.exists():
                return None 
            df = pd.read_csv(csv_path, encoding="utf-8")
            df["출발역"] = df["출발역"].astype(str).str.replace("역", "").str.strip().str.lower()
            df["호선"] = df["호선"].astype(str).str.strip().str.lower()
            df["요일구분"] = df["요일구분"].astype(str).str.strip()
            df["time_str"] = df["time_str"].astype(str).str.strip()
            return df
        except Exception:
            return None
    
    def normalize_time_slot(self, time_str):
        try:
            # 🔥 [핵심 수정] ISO 포맷(T가 포함된 긴 문자열)이 들어오면 시간만 잘라냄
            if "T" in time_str:
                # "2026-01-29T18:30:00.000Z" -> "18:30"
                time_str = time_str.split("T")[1][:5]
            
            h, m = map(int, time_str.split(":"))
            m = 0 if m < 30 else 30
            return f"{h:02d}:{m:02d}"
        except:
            # 에러나면 로그 찍고 기본값 반환
            print(f"⚠️ [시간 변환 실패] 입력값: {time_str} -> 기본값 09:00 사용")
            return "09:00"

    def normalize_station(self, name: str) -> str:
        name = name.split("(")[0] 
        return name.replace("역", "").strip().lower()

    def normalize_day(self, day):
        if day in ["평일", "주중"]: return "평일"
        if day in ["토", "토요일"]: return "토요일"
        return "일요일"

    def normalize_line_name(self, line_name: str) -> str:
        name = line_name.replace("수도권", "").strip()
        name = name.split("(")[0].strip()
        name = name.replace(".", "").replace(" ", "").lower()
        return name

    def time_weight(self, time_str):
        try:
            hour = int(time_str.split(":")[0])
            # 🔥 [가중치] 출퇴근 시간 1.5배 적용
            if 7 <= hour <= 9: return 1.5
            if 18 <= hour <= 20: return 1.3
            return 1.0
        except:
            return 1.0

    def get_segment_congestion(self, df, day, line, station, time_str):
        if "도보" in line or line.strip() == "": return 0.0
        if df is None: return 50.0

        day_norm = self.normalize_day(day)
        time_norm = self.normalize_time_slot(time_str)
        station_norm = self.normalize_station(station)
        line_norm = self.normalize_line_name(line)

        rows = df[
            (df["요일구분"] == day_norm) &
            (df["호선"] == line_norm) &  
            (df["출발역"] == station_norm) &
            (df["time_str"] == time_norm)
        ]

        if rows.empty: 
            try:
                hour = int(time_str.split(":")[0])
                
                # 새벽(07시 이전)이나 밤(23시 이후)인데 데이터가 없다? -> 사람이 없다는 뜻!
                if hour < 7 or hour >= 23:
                    return 20.0  # 여유 (초록색 🟢)
                
                # 낮 시간에 데이터가 없으면? -> 뭔가 이상하니까 보통으로 처리
                return 50.0  # 보통 (주황색 🟠)
            except:
                return 50.0

        return float(rows["weighted_congestion"].mean())

    def transfer_penalty(self, congestion, base=8):
        if congestion >= 35: return base * 1.5
        return base

    def peak_congestion_penalty(self, segment_details, threshold=40):
        penalty = 0
        consecutive = 0
        for seg in segment_details:
            if seg["congestion"] >= threshold:
                consecutive += 1
                if consecutive >= 2: penalty += 20 * consecutive
            else:
                consecutive = 0
        return penalty

    def max_congestion_penalty(self, segment_details):
        max_c = max(seg["congestion"] for seg in segment_details)
        if max_c >= 45: return (max_c - 40) * 20
        return 0

    def short_segment_penalty(self, route: Route):
        count = sum(1 for s in route.segments if s.duration < 180) 
        return count * 15

    def calculate_route_score(self, route: Route, day: str = "평일", time_str: Optional[str] = None):
        score = 0.0
        segment_details = []
        
        for i, seg in enumerate(route.segments):
            current_time = time_str or "09:00"
            
            # 1. 원본 혼잡도 조회
            raw_congestion = self.get_segment_congestion(
                self.congestion_df, day, seg.line_number, 
                seg.from_station.station_name, current_time
            )

            # 2. 시간 가중치 가져오기 (예: 1.5)
            weight = self.time_weight(current_time)

            # 3. 정렬용 점수 계산 (원본 * 시간 * 이동시간)
            weighted_score = raw_congestion * (seg.duration / 60) * weight
            score += weighted_score

            # 4. 🔥 [핵심 수정] 뱃지용 혼잡도에도 가중치 적용!
            # 이제 화면에 표시되는 혼잡도도 1.5배 뻥튀기된 값이 저장됩니다.
            display_congestion = raw_congestion * weight

            segment_details.append({
                "line": seg.line_number,
                "station": seg.from_station.station_name,
                "congestion": round(display_congestion, 2), # <-- 여기가 수정됨
                "segment_score": round(weighted_score, 2),
                "is_transfer": False
            })

        score += self.peak_congestion_penalty(segment_details)
        score += self.max_congestion_penalty(segment_details)
        score += self.short_segment_penalty(route)
        
        return round(score, 2), segment_details
    
    def calculate_avg_congestion(self, segment_details):
        if not segment_details: return 0.0
        real_segments = [s for s in segment_details if s["congestion"] > 0]
        if not real_segments: return 0.0
        return round(sum(s["congestion"] for s in real_segments) / len(real_segments), 2)

    def get_congestion_level(self, avg_congestion: float) -> str:
        # 기준 점수는 그대로 유지하되, 사용자에게 보여줄 '멘트'를 바꿉니다.
        if avg_congestion < 25: 
            return "여유 🟢"      # 기존: 여유
        elif avg_congestion < 45: 
            return "쾌적 🟡"      # 기존: 쾌적
        elif avg_congestion < 70: 
            return "보통 🟠"      # 기존: 보통 (솔직한 표현!)
        else: 
            return "혼잡 🔴"       # 기존: 혼잡