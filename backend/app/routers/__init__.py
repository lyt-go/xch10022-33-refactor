"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import citation, resource

# citation 为固定前缀 /api/citation-review，须先于动态的 /api/{module} 注册。
ROUTERS = [citation, resource]
