"""
경로 조회 API 라우터 (보정 로직 완전 삭제됨)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional, List
import uuid
import hashlib
import pytz
from datetime import datetime, timedelta
from app.schemas.route import (
    RouteResponse, StationInfo, Route, RouteType, 
    SearchResponse, RouteDetail, SegmentResponse, SegmentType, RouteRequest
)
from app.services.route_service import RouteService, ComfortRouteService
from app.services.odsay_service import ODSayService
from app.services.congestion_service import CongestionService
from app.services.llm_service import LLMService
from app.services.fast_transfer_service import FastTransferService

router = APIRouter(prefix="/routes", tags=["routes"])

def get_route_service() -> RouteService:
    odsay_service = None
    try:
        odsay_service = ODSayService()
        print(f"[API] ODSay 서비스 초기화 성공")
    except Exception as e:
        print(f"[API] ODSay 서비스 초기화 실패: {str(e)}")
        odsay_service = None
    return RouteService(odsay_service=odsay_service)

def get_comfort_route_service(route_service: RouteService = Depends(get_route_service)) -> ComfortRouteService:
    return ComfortRouteService(route_service=route_service)

def get_fast_transfer_service() -> FastTransferService:
    return FastTransferService()

def map_route_to_detail(route: Route, fast_transfer_service: FastTransferService = None) -> RouteDetail:
    route_signature = tuple(
        (seg.from_station.station_id, seg.to_station.station_id, seg.line_number)
        for seg in route.segments
    )
    signature_str = str(route_signature)
    route_id = hashlib.md5(signature_str.encode()).hexdigest()
    
    total_time = round(route.total_duration / 60)
    now = datetime.now()
    arrival_dt = now + timedelta(seconds=route.total_duration)
    arrival_time = arrival_dt.strftime("%H:%M")
    total_walk_time = round(route.total_walking_time / 60)
    transfer_count = len(route.transfers)
    
    congestion_status = "보통 🟠"
    if route.congestion_level:
        congestion_status = route.congestion_level
    
    new_segments = []
    transfer_idx = 0
    
    for i, seg in enumerate(route.segments):
        seg_type = SegmentType.SUBWAY
        label = seg.line_number
        is_walk_seg = (seg.line_number == "도보")
        
        start_name = None
        end_name = None
        fast_transfer_door = None
        
        if is_walk_seg:
            seg_type = SegmentType.WALK
            label = "도보"
        else:
            seg_type = SegmentType.SUBWAY
            label = seg.line_number
            if "수도권" in label: label = label.replace("수도권 ", "")
            if "호선" in label: label = label.replace("호선", "")
            
            start_name = seg.from_station.station_name
            end_name = seg.to_station.station_name
            
            if i < len(route.segments) - 1:
                next_seg = route.segments[i+1]
                next_line = None
                if next_seg.line_number == "도보":
                    if i + 2 < len(route.segments):
                        next_next_seg = route.segments[i+2]
                        if next_next_seg.line_number != "도보":
                            next_line = next_next_seg.line_number
                else:
                    if next_seg.line_number != seg.line_number:
                        next_line = next_seg.line_number
                
                if next_line:
                    curr_line_clean = seg.line_number.replace("수도권 ", "")
                    next_line_clean = next_line.replace("수도권 ", "")
                    if fast_transfer_service:
                        door = fast_transfer_service.get_fast_transfer(
                            station_name=end_name,
                            station_id=seg.to_station.station_id,
                            from_line=curr_line_clean,
                            to_line=next_line_clean
                        )
                        if door: fast_transfer_door = door

        minutes = round(seg.duration / 60)
        if minutes == 0 and seg.duration > 0: minutes = 1
            
        new_segments.append(SegmentResponse(
            type=seg_type, 
            label=label, 
            minutes=minutes,
            start_station_name=start_name,
            end_station_name=end_name,
            fast_transfer_door=fast_transfer_door
        ))
        
        if i < len(route.segments) - 1:
            next_seg = route.segments[i+1]
            curr_is_sub = (seg.line_number != "도보")
            next_is_sub = (next_seg.line_number != "도보")
            
            if curr_is_sub and next_is_sub and seg.line_number != next_seg.line_number:
                trans_min = 5 
                if transfer_idx < len(route.transfers):
                    trans_info = route.transfers[transfer_idx]
                    trans_min = round(trans_info.walking_time / 60)
                    if trans_min == 0 and trans_info.walking_time > 0: trans_min = 1
                    transfer_idx += 1
                new_segments.append(SegmentResponse(type=SegmentType.TRANSFER, label="환승", minutes=trans_min))

    summary = route.llm_description
    if route.route_type == RouteType.COMFORT and route.comfort_explanation:
        summary = route.comfort_explanation

    return RouteDetail(
        route_id=route_id,
        congestion_status=congestion_status,
        total_time=total_time,
        arrival_time=arrival_time,
        total_walk_time=total_walk_time,
        transfer_count=transfer_count,
        segments=new_segments,
        summary=summary
    )

@router.post("/search", response_model=SearchResponse)
async def get_routes(
    request: RouteRequest,
    route_service: RouteService = Depends(get_route_service),
    comfort_route_service: ComfortRouteService = Depends(get_comfort_route_service),
    fast_transfer_service: FastTransferService = Depends(get_fast_transfer_service)
):
    try:
        from_station = request.from_station
        to_station = request.to_station
        departure_time = request.searched_time
        formatted_time = "00:00"
        try:
            # 1. 일단 현재 한국 시간을 기본값으로 설정
            kst_tz = pytz.timezone('Asia/Seoul')
            now_kst = datetime.now(kst_tz)
            formatted_time = now_kst.strftime("%H:%M")

            if departure_time:
                if "T" in departure_time:
                    # ISO 형식(06:13:00Z)을 KST(15:13)로 변환하는 핵심 로직
                    clean_time = departure_time.replace("Z", "+00:00")
                    dt_obj = datetime.fromisoformat(clean_time)
                    dt_kst = dt_obj.astimezone(kst_tz) # UTC를 한국 시간으로 변환
                    formatted_time = dt_kst.strftime("%H:%M")
                    print(f"[API] 시간 변환 성공 (UTC -> KST): {departure_time} -> {formatted_time}")
                else:
                    formatted_time = departure_time[:5]
                    print(f"[API] 단순 시간 문자열 사용: {formatted_time}")
        except Exception as e:
            print(f"⚠️ [시간 변환 실패] {e}. 현재 시간({formatted_time}) 사용")

        search_group_id = str(uuid.uuid4())

        congestion_service = CongestionService()
        llm_service = LLMService()

        all_routes = await route_service.get_all_routes_once(from_station, to_station, formatted_time)
        if not all_routes:
            raise HTTPException(status_code=404, detail="경로를 찾을 수 없습니다.")

        fastest_route = min(all_routes, key=lambda r: r.total_duration)
        fastest_route.route_type = RouteType.FASTEST

        min_walk_route = min(all_routes, key=lambda r: r.total_walking_time)
        min_walk_route.route_type = RouteType.MIN_WALK

        comfort_candidates = all_routes

        def get_route_signature(r: Route):
            return tuple(
                (seg.from_station.station_id, seg.to_station.station_id, seg.line_number)
                for seg in r.segments
            )

        fastest_sig = get_route_signature(fastest_route)
        min_walk_sig = get_route_signature(min_walk_route)

        best_comfort = None

        for c in comfort_candidates:
            try:
                score, details = congestion_service.calculate_route_score(c, time_str=formatted_time)
                avg_congestion = congestion_service.calculate_avg_congestion(details)
                level = congestion_service.get_congestion_level(avg_congestion)
                
                c.congestion_score = score
                c.congestion_level = level
                c.avg_congestion = avg_congestion
            except Exception as e:
                print(f"[API] comfort 후보 혼잡 계산 실패: {e}")
                c.congestion_score = 1000.0
                c.congestion_level = "보통 🟠"
                c.avg_congestion = 50.0

        valid_candidates = [c for c in comfort_candidates if c.congestion_score is not None]
        if not valid_candidates: valid_candidates = comfort_candidates
        valid_candidates.sort(key=lambda x: (x.congestion_score, x.total_duration))

        best_comfort = valid_candidates[0]
        best_comfort.route_type = RouteType.COMFORT
        best_comfort_sig = get_route_signature(best_comfort)

        if fastest_sig == min_walk_sig and fastest_sig == best_comfort_sig:
            print("[API] 3가지 경로가 모두 동일함. 대체 comfort 탐색")
            for cand in valid_candidates:
                if get_route_signature(cand) != fastest_sig:
                    best_comfort = cand
                    best_comfort.route_type = RouteType.COMFORT
                    break

        final_routes = [fastest_route, min_walk_route, best_comfort]

        for r in final_routes:
            try:
                score, details = congestion_service.calculate_route_score(r, time_str=formatted_time)
                avg_congestion = congestion_service.calculate_avg_congestion(details)
                level = congestion_service.get_congestion_level(avg_congestion)
        
                # r 객체에 값 저장
                r.congestion_score = score
                r.congestion_level = level
                r.avg_congestion = avg_congestion

                r_dict = r.model_dump() if hasattr(r, "model_dump") else r
                desc = await llm_service.generate_route_explanation(r_dict, score, level, details)

                r.llm_description = desc
                if r.route_type == RouteType.COMFORT:
                    r.comfort_explanation = desc

                print(f"[API] LLM attached → {r.route_type} (Level: {level})")

            except Exception as e:
                print(f"[API] LLM/혼잡 처리 실패 ({r.route_type}): {e}")
                r.congestion_level = "알 수 없음"
                r.avg_congestion = 50.0

        min_time_detail = map_route_to_detail(fastest_route, fast_transfer_service)
        min_walking_detail = map_route_to_detail(min_walk_route, fast_transfer_service)
        min_crowding_detail = map_route_to_detail(best_comfort, fast_transfer_service)

        # 🔥 [확인 완료] 보정 로직 완전히 제거됨

        return SearchResponse(
            search_group_id=search_group_id,
            min_time=min_time_detail,
            min_crowding=min_crowding_detail,
            min_walking=min_walking_detail
        )

    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Internal Server Error: {str(e)}")