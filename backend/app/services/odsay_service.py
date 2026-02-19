"""
ODSay API 서비스
"""
import httpx
from typing import Optional, Dict, Any, List
from app.core.config import settings
from app.services.rate_limiter import RateLimiter

class ODSayService:
    """ODSay API 서비스"""
    
    def __init__(self, api_key: Optional[str] = None):
        """
        ODSay 서비스 초기화
        """
        self.api_key = api_key or settings.ODSAY_API_KEY
        self.base_url = "https://api.odsay.com/v1/api"
        
        if not self.api_key:
            raise ValueError("ODSay API 키가 필요합니다. 환경변수 ODSAY_API_KEY를 설정하세요.")
        
        # Rate Limiter 초기화
        self.rate_limiter = RateLimiter(
            per_second=2,
            per_minute=30,
            per_5minutes=100
        )
    
    async def search_station(
        self,
        station_name: str,
        lang: int = 0
    ) -> List[Dict[str, Any]]:
        """
        대중교통 정류장 검색
        """
        await self.rate_limiter.wait_if_needed()
        
        url = f"{self.base_url}/searchStation"
        params = {
            "apiKey": self.api_key,
            "stationName": station_name,
            "lang": lang,
            "output": "json"
        }
        
        async with httpx.AsyncClient() as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
            
            # 디버깅 로그
            print(f"[ODSay] 역 검색 API 호출: {station_name}")
            
            result = data.get("result")

            # 성공 케이스
            if isinstance(result, dict):
                stations = result.get("station", [])
                if isinstance(stations, list) and stations:
                    return stations
                if isinstance(stations, dict):
                    return [stations]
                return []

            # 레거시 처리
            if result == "OK":
                result_data = data.get("result", {})
                if isinstance(result_data, dict):
                    stations = result_data.get("station", [])
                    return stations if isinstance(stations, list) else [stations]
                return result_data if isinstance(result_data, list) else []

            # 에러 처리
            return []
    
    async def search_route(
        self,
        sx: float,
        sy: float,
        ex: float,
        ey: float,
        search_type: int = 0,
        search_path_type: int = 0,
        lang: int = 0
    ) -> Dict[str, Any]:
        """
        대중교통 길찾기
        """
        await self.rate_limiter.wait_if_needed()
        
        url = f"{self.base_url}/searchPubTransPath"
        params = {
            "apiKey": self.api_key,
            "SX": sx,
            "SY": sy,
            "EX": ex,
            "EY": ey,
            "SearchType": search_type,
            "SearchPathType": search_path_type,
            "lang": lang,
            "output": "json"
        }
        
        async with httpx.AsyncClient() as client:
            print(f"[ODSay] 경로 검색 요청: {params}")
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
            
            result = data.get("result")
            if isinstance(result, dict):
                return result
            
            # 결과 없음 또는 에러
            if "error" in data:
                print(f"[ODSay] 경로 검색 실패: {data['error']}")
            return {}
    
    async def search_route_by_station_name(
        self,
        departure_station: str,
        arrival_station: str,
        search_type: int = 0,
        search_path_type: int = 1,  # 지하철만
        lang: int = 0
    ) -> Dict[str, Any]:
        """
        역 이름으로 대중교통 길찾기 (지하철 우선 검색 + Fallback 적용)
        """
        # 1. 출발역 검색
        print(f"[ODSay] 출발역 검색: {departure_station}")
        departure_stations = await self.search_station(departure_station, lang)
        
        if not departure_stations:
            # 검색 결과가 아예 없는 경우
            print(f"[ODSay] '{departure_station}' 검색 결과 없음")
            raise ValueError(f"출발역 '{departure_station}'을 찾을 수 없습니다.")
            
        # [핵심 수정] 지하철역(Class 2) 우선 필터링
        subway_dep = [s for s in departure_stations if s.get("stationClass") == 2]
        
        if subway_dep:
            dep_station = subway_dep[0]
            print(f"[ODSay] 출발역(지하철) 선택됨: {dep_station.get('stationName')}")
        else:
            # 지하철역이 없으면 첫 번째 결과 사용 (Fallback)
            dep_station = departure_stations[0]
            print(f"[ODSay] 출발역(일반/버스) 대체 선택: {dep_station.get('stationName')}")
        
        sx = float(dep_station.get("x", 0))
        sy = float(dep_station.get("y", 0))
        
        # 2. 도착역 검색
        print(f"[ODSay] 도착역 검색: {arrival_station}")
        arrival_stations = await self.search_station(arrival_station, lang)
        
        if not arrival_stations:
            print(f"[ODSay] '{arrival_station}' 검색 결과 없음")
            raise ValueError(f"도착역 '{arrival_station}'을 찾을 수 없습니다.")
        
        # [핵심 수정] 도착역도 동일하게 처리
        subway_arr = [s for s in arrival_stations if s.get("stationClass") == 2]
        
        if subway_arr:
            arr_station = subway_arr[0]
            print(f"[ODSay] 도착역(지하철) 선택됨: {arr_station.get('stationName')}")
        else:
            arr_station = arrival_stations[0]
            print(f"[ODSay] 도착역(일반/버스) 대체 선택: {arr_station.get('stationName')}")

        ex = float(arr_station.get("x", 0))
        ey = float(arr_station.get("y", 0))
        
        # 3. 경로 검색
        print(f"[ODSay] 경로 검색 시작: ({sx}, {sy}) → ({ex}, {ey})")
        return await self.search_route(sx, sy, ex, ey, search_type, search_path_type, lang)