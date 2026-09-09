from __future__ import annotations

from collections import OrderedDict
from typing import Callable, Generic, Hashable, Optional, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class LRUCache(Generic[K, V]):
    """개수 상한 LRU 캐시. 뷰어 렌더 캐시(M1)와 M3 썸네일 캐시가 공유 가능한 최소 메커니즘.

    상한을 넘으면 가장 오래 안 쓴 항목부터 제거하고 on_evict로 통지한다(캐시 소유자가
    화면에 붙은 아이템을 placeholder로 되돌리는 등 후처리를 할 수 있도록).
    """

    def __init__(self, max_size: int, on_evict: Optional[Callable[[K, V], None]] = None):
        if max_size < 1:
            raise ValueError("max_size는 1 이상이어야 함")
        self._max_size = max_size
        self._on_evict = on_evict
        self._data: "OrderedDict[K, V]" = OrderedDict()

    def get(self, key: K) -> Optional[V]:
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key: K, value: V) -> None:
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = value
        while len(self._data) > self._max_size:
            evicted_key, evicted_value = self._data.popitem(last=False)
            if self._on_evict is not None:
                self._on_evict(evicted_key, evicted_value)

    def clear(self) -> None:
        self._data.clear()

    def invalidate(self, key: K) -> None:
        """특정 키만 비운다(evict 콜백 호출 안 함 — 페이지가 없어진 게 아니라 내용만
        바뀐 경우라 "플레이스홀더로 되돌리기"가 필요 없다. M5 스탬프가 페이지 콘텐츠에
        직접 이미지를 구워 넣을 때, 그 한 페이지의 캐시된 픽스맵만 무효화하는 용도)."""
        self._data.pop(key, None)

    def set_on_evict(self, callback: Optional[Callable[[K, V], None]]) -> None:
        self._on_evict = callback

    def ensure_capacity(self, min_size: int) -> None:
        """상한을 min_size 이상으로 키운다(줄이지는 않음)."""
        if min_size > self._max_size:
            self._max_size = min_size

    def __contains__(self, key: K) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)
