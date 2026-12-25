# 第 23 篇：Godot 物理架构概述

> **本卷定位**: 第三卷 物理系统（14 篇）  
> **前置知识**: 第一卷 引擎核心架构  
> **难度等级**: ⭐⭐⭐⭐ 高级

---

## 📖 本章导读

物理系统是游戏引擎的核心组件之一，负责模拟现实世界的物理行为，包括刚体运动、碰撞检测、关节约束等。Godot 4.x 内置了强大的物理引擎，支持 2D 和 3D 物理模拟，并提供了灵活的 API 供开发者扩展。

本章将深入探讨 Godot 物理系统的整体架构、物理引擎选择、核心组件以及物理模拟的基本原理。

---

## 🎯 学习目标

- 理解 Godot 物理系统的整体架构
- 掌握 2D 和 3D 物理引擎的区别
- 了解物理服务器的工作机制
- 熟悉物理对象的生命周期
- 能够选择合适的物理引擎配置

---

## 1. 物理系统架构

### 1.1 物理系统层次

```
Godot 物理架构层次:
┌─────────────────────────────────────────────────────────────┐
│                      物理系统层次                            │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  游戏逻辑层 (Game Logic)                                    │
│  └─▶ GDScript/C++ 脚本控制物理行为                          │
│                                                             │
│  场景层 (Scene Layer)                                       │
│  └─▶ RigidBody, CharacterBody, Area 等节点                   │
│                                                             │
│  物理服务器层 (Physics Server)                              │
│  └─▶ PhysicsServer3D / PhysicsServer2D                      │
│                                                             │
│  物理引擎层 (Physics Engine)                                │
│  ├─▶ Godot Physics (内置)                                   │
│  └─▶ 第三方引擎 (可选)                                      │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

### 1.2 物理服务器

```gdscript
# 访问物理服务器：PhysicsServer3D 本身就是全局单例，直接调用即可
# 创建物理空间
var space := PhysicsServer3D.space_create()
PhysicsServer3D.space_set_active(space, true)

# 创建刚体并放入空间
var body := PhysicsServer3D.body_create()
PhysicsServer3D.body_set_space(body, space)

# 设置物理属性
PhysicsServer3D.body_set_mode(body, PhysicsServer3D.BODY_MODE_RIGID)
PhysicsServer3D.body_set_state(body, PhysicsServer3D.BODY_STATE_TRANSFORM, Transform3D())

# 必须给刚体挂上形状，否则它不会与任何东西碰撞
var shape := PhysicsServer3D.sphere_shape_create()
PhysicsServer3D.shape_set_data(shape, 0.5)   # 半径 0.5
PhysicsServer3D.body_add_shape(body, shape, Transform3D())
```

> ⚠️ **用服务器 API 还是节点 API？**
>
> | 场景 | 建议 |
> |------|------|
> | 常规游戏对象（会进场景树、要挂网格/碰撞形状子节点） | **节点 API**：`RigidBody3D` + `CollisionShape3D`。省掉手写 RID 生命周期与信号绑定 |
> | 纯逻辑仿真、程序化生成海量简单体、网络同步层自己管状态 | **服务器 API**：`PhysicsServer3D`。绕过节点开销，直接操作 RID |
> | 需要在 `_integrate_forces` 里读接触数据 | 两者都要：节点提供回调，服务器提供 `body_get_direct_state()` |
>
> 代价对比：服务器 API 要自己负责 `body_add_shape()`（漏掉刚体就永远不碰撞）、空间归属、状态同步回调与对象销毁；节点 API 替你做了这些，但每个对象多一层节点与信号开销。**默认用节点 API，只有在实测节点开销成为瓶颈时再下沉到服务器层。**

### 1.3 物理进程

```
物理更新流程:
┌─────────────────────────────────────────────────────────────┐
│                      物理更新循环                            │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  1. 输入处理                                                 │
│     └─▶ 收集玩家输入、AI 控制                                │
│                                                             │
│  2. 应用力/冲量                                              │
│     └─▶ 重力、外力、冲量                                     │
│                                                             │
│  3. 积分运动                                                 │
│     └─▶ 更新位置、速度                                       │
│                                                             │
│  4. 碰撞检测                                                 │
│     └─▶ 检测碰撞对                                           │
│                                                             │
│  5. 碰撞解决                                                 │
│     └─▶ 应用冲量、摩擦力                                     │
│                                                             │
│  6. 约束解决                                                 │
│     └─▶ 关节、接触约束                                       │
│                                                             │
│  7. 更新变换                                                 │
│     └─▶ 同步到场景节点                                       │
│                                                             │
│  8. 触发信号                                                 │
│     └─▶ body_entered, area_entered 等                        │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

---

## 2. 物理引擎选择

### 2.1 Godot Physics（内置）

Godot 4.x 自带两套 3D 物理实现：**Godot Physics**（引擎自研）与 **Jolt Physics**（4.4 起作为内置模块随引擎分发）。4.3 及以前默认使用 Godot Physics；**4.6 起新建 3D 项目默认使用 Jolt**（已有项目保持原设置不变）。两者是相互独立的实现：

```
Godot Physics 特点:
├── 专为 Godot 优化
├── 支持 2D 和 3D
├── 与引擎深度集成
├── 开源免费
├── 持续开发中
└── 性能不断提升
```

### 2.2 可选的物理实现

| 引擎 | 类型 | 特点 | 适用场景 |
|------|------|------|----------|
| Godot Physics | 内置（默认） | 与引擎深度集成、可控性强 | 通用游戏、2D |
| Jolt Physics | 内置模块（4.4+） | 多线程、刚体密集场景更稳定 | 大型 3D、物理模拟为主 |
| Bullet | 已于 Godot 4.0 移除 | Godot 3.x 曾以模块形式提供 | 仅作历史参考 |
| PhysX | 从未获官方支持 | NVIDIA 物理引擎，需自行通过 GDExtension 接入 | 不推荐 |

> 需要澄清一个常见误解：Godot Physics 与 Jolt 是两套独立实现，不存在“Godot Physics 基于 Jolt 分支”的关系。
> 切换方式为「项目设置 → 物理 → 3D → 物理引擎」。

### 2.3 配置物理引擎

```gdscript
# 项目设置中配置物理引擎：项目设置 → 物理 → 3D

# 读取当前配置：返回 "DEFAULT"、"GodotPhysics3D" 或 "Jolt Physics"
#   注意：4.4 内置 Jolt 模块注册到物理服务器时的名字是带空格的 "Jolt Physics"
#   （见 modules/jolt_physics/register_types.cpp 的 register_server 调用）
func get_physics_engine_name() -> String:
    return str(ProjectSettings.get_setting("physics/3d/physics_engine", "DEFAULT"))

# 低层能力探测：确认真实存在的 PhysicsServer3D 接口
func check_physics_features() -> void:
    if PhysicsServer3D.has_method("body_set_ray_pickable"):
        print("支持射线拾取")
    # 4.x 的 CCD 只有开/关两态，服务器层只有这一个开关接口，
    # 不存在 "…_mode" 或 "…_threshold" 之类的变体。
    if PhysicsServer3D.has_method("body_set_enable_continuous_collision_detection"):
        print("支持 CCD 连续碰撞检测")
```

---

## 3. 物理对象类型

### 3.1 物理节点继承结构

```
物理节点继承图 (3D):
Node3D
    ├── RigidBody3D           # 刚体（受物理控制）
    ├── CharacterBody3D       # 角色控制器（玩家/NPC）
    ├── AnimatableBody3D      # 可动画刚体
    ├── Area3D                # 区域（检测/力场）
    └── StaticBody3D          # 静态刚体（不可移动）

物理节点继承图 (2D):
Node2D
    ├── RigidBody2D
    ├── CharacterBody2D
    ├── AnimatableBody2D
    ├── Area2D
    └── StaticBody2D
```

### 3.2 刚体模式对比

| 类型 | 运动控制 | 碰撞响应 | 适用场景 |
|------|----------|----------|----------|
| RigidBody | 物理引擎 | 完整 | 掉落物体、爆炸碎片 |
| CharacterBody | 脚本控制 | 滑动/碰撞 | 玩家角色、NPC |
| AnimatableBody | 动画/脚本 | 推送其他物体 | 移动平台、门 |
| StaticBody | 不可移动 | 阻挡 | 墙壁、地面 |
| Area | 无实体 | 检测/力场 | 触发区、拾取物 |

### 3.3 创建物理对象

```gdscript
# 创建刚体
func create_rigid_body():
    var body = RigidBody3D.new()
    body.mass = 1.0
    body.linear_damp = 0.1
    body.angular_damp = 0.1
    
    # 添加碰撞形状
    var collision = CollisionShape3D.new()
    var shape = SphereShape3D.new()
    shape.radius = 0.5
    collision.shape = shape
    body.add_child(collision)
    
    # 添加网格
    var mesh = MeshInstance3D.new()
    var sphere_mesh = SphereMesh.new()
    sphere_mesh.radius = 0.5
    mesh.mesh = sphere_mesh
    body.add_child(mesh)
    
    return body

# 创建角色控制器
func create_character_body():
    var body = CharacterBody3D.new()
    
    # 添加碰撞形状
    var collision = CollisionShape3D.new()
    var shape = CapsuleShape3D.new()
    shape.radius = 0.4
    shape.height = 1.8
    collision.shape = shape
    body.add_child(collision)
    
    return body

# 创建区域
func create_area():
    var area = Area3D.new()
    
    # 添加碰撞形状
    var collision = CollisionShape3D.new()
    var shape = BoxShape3D.new()
    shape.size = Vector3(2, 2, 2)
    collision.shape = shape
    area.add_child(collision)
    
    # 连接信号
    area.body_entered.connect(_on_body_entered)
    area.body_exited.connect(_on_body_exited)
    
    return area
```

---

## 4. 碰撞形状

### 4.1 内置碰撞形状类型

```
3D 碰撞形状:
├── BoxShape3D             # 盒形
├── SphereShape3D          # 球形
├── CylinderShape3D        # 圆柱
├── CapsuleShape3D         # 胶囊
├── ConeShape3D            # 圆锥
├── PlaneShape3D           # 平面
├── RayShape3D             # 射线
├── SegmentShape3D         # 线段
├── ConvexPolygonShape3D   # 凸多边形
├── ConcavePolygonShape3D  # 凹多边形（三角网格）——只能用于 StaticBody3D
├── HeightMapShape3D       # 高度图——只能用于 StaticBody3D
└── WorldBoundaryShape3D   # 世界边界（无限平面）

2D 碰撞形状:
├── RectangleShape2D    # 矩形
├── CircleShape2D       # 圆形
├── CapsuleShape2D      # 胶囊
├── SegmentShape2D      # 线段
├── RayShape2D          # 射线
├── WorldBoundaryShape2D # 世界边界
├── ConvexPolygonShape2D # 凸多边形
└── ConcavePolygonShape2D # 凹多边形（仅静态体）
```

> **凹多边形与高度图只能挂在 `StaticBody3D` 上**：它们是三角形集合而非凸体，物理引擎无法对它们做动态刚体的接触求解，强行给 `RigidBody3D` 使用会报形状类型不受支持。需要动态凹形物体时，用若干凸多边形拼出近似形状。

### 4.2 碰撞形状选择指南

| 形状 | 性能 | 精度 | 适用场景 |
|------|------|------|----------|
| 球体 | 极高 | 低 | 简单物体、角色头部 |
| 盒体 | 高 | 中 | 箱子、建筑物 |
| 胶囊 | 高 | 中 | 角色身体 |
| 圆柱 | 中 | 中 | 柱子、管道 |
| 凸多边形 | 低 | 高 | 复杂静态物体 |
| 凹多边形 | 极低 | 极高 | 地形、复杂网格（仅 StaticBody3D） |

### 4.3 复合碰撞形状

```gdscript
# 创建复合碰撞形状
func create_complex_collision():
    var body = RigidBody3D.new()
    
    # 子碰撞形状 1
    var shape1 = CollisionShape3D.new()
    shape1.shape = BoxShape3D.new()
    shape1.shape.size = Vector3(1, 1, 1)
    shape1.position = Vector3(0, 0.5, 0)
    body.add_child(shape1)
    
    # 子碰撞形状 2
    var shape2 = CollisionShape3D.new()
    shape2.shape = SphereShape3D.new()
    shape2.shape.radius = 0.5
    shape2.position = Vector3(0, 1.25, 0)
    body.add_child(shape2)
    
    return body
```

---

## 5. 物理材质

### 5.1 PhysicsMaterial

```gdscript
# 创建物理材质
var physics_material = PhysicsMaterial.new()
physics_material.friction = 0.8      # 摩擦力 (0-1)
physics_material.bounce = 0.3        # 弹性 (0-1)
physics_material.absorbent = false    # 吸收性：布尔开关，语义是"相减对方的弹性而非相加"
physics_material.rough = false        # false 时取双方较小的摩擦值

# 应用到刚体
var body = RigidBody3D.new()
body.physics_material_override = physics_material
```

> `absorbent` 是 **bool**（不是 0~1 的浮点）：置为 `true` 表示碰撞时**从对方的弹性里减去自己的弹性**，而不是把两者相加。详见第 26 篇。

### 5.2 物理材质预设

```gdscript
# 常见物理材质预设
class_name PhysicsMaterialPresets

static func create_ice() -> PhysicsMaterial:
    var mat = PhysicsMaterial.new()
    mat.friction = 0.05
    mat.bounce = 0.1
    return mat

static func create_rubber() -> PhysicsMaterial:
    var mat = PhysicsMaterial.new()
    mat.friction = 0.9
    mat.bounce = 0.8
    return mat

static func create_metal() -> PhysicsMaterial:
    var mat = PhysicsMaterial.new()
    mat.friction = 0.4
    mat.bounce = 0.3
    return mat

static func create_wood() -> PhysicsMaterial:
    var mat = PhysicsMaterial.new()
    mat.friction = 0.6
    mat.bounce = 0.2
    return mat
```

---

## 6. 物理查询

### 6.1 射线投射（Raycast）

```gdscript
# 射线投射
func raycast_query(from: Vector3, to: Vector3, collision_mask: int = 1) -> Dictionary:
    var space_state = get_world_3d().direct_space_state
    var query = PhysicsRayQueryParameters3D.create(from, to, collision_mask)
    # exclude 是 RID[] 类型：必须传节点的 get_rid()，不能直接传节点本身
    # （get_rid() 由 CollisionObject3D 提供，所以这个脚本要挂在物理体或 Area3D 上）
    query.exclude = [self.get_rid()]
    
    var result = space_state.intersect_ray(query)
    
    if result.is_empty():
        return {"hit": false}
    
    return {
        "hit": true,
        "position": result.position,
        "normal": result.normal,
        "collider": result.collider,
        "collider_id": result.collider_id
    }

# 使用示例
func _process(delta):
    var from = global_transform.origin
    var to = from + -global_transform.basis.z * 100  # 向前 100 单位
    
    var result = raycast_query(from, to)
    if result.hit:
        print("Hit: ", result.collider.name)
        print("Position: ", result.position)
```

### 6.2 形状投射（Shape Cast）

```gdscript
# 形状投射
func shape_cast_query(shape: Shape3D, from_transform: Transform3D, motion: Vector3) -> Array:
    var space_state = get_world_3d().direct_space_state
    var query = PhysicsShapeQueryParameters3D.new()
    query.shape = shape
    query.transform = from_transform
    query.motion = motion
    query.collision_mask = 1
    
    var results = space_state.intersect_shape(query)
    return results
```

### 6.3 区域查询

```gdscript
# 区域查询（查找区域内的物体）
func area_query(position: Vector3, radius: float) -> Array:
    var space_state = get_world_3d().direct_space_state
    var query = PhysicsShapeQueryParameters3D.new()
    query.shape = SphereShape3D.new()
    query.shape.radius = radius
    query.transform = Transform3D(Basis(), position)
    query.collision_mask = 1
    
    var results = space_state.intersect_shape(query)
    
    var colliders = []
    for result in results:
        colliders.append(result.collider)
    
    return colliders
```

---

## 7. 物理层和掩码

### 7.1 碰撞层配置

```
碰撞层/掩码 (32 位):
┌─────────────────────────────────────────────────────────────┐
│  位 0:  玩家                                                 │
│  位 1:  敌人                                                 │
│  位 2:  玩家投射物                                           │
│  位 3:  敌人投射物                                           │
│  位 4:  环境                                                 │
│  位 5:  触发器                                               │
│  位 6:  UI                                                   │
│  ...                                                         │
│  位 31: 调试                                                 │
└─────────────────────────────────────────────────────────────┘
```

### 7.2 配置碰撞层

```gdscript
# 设置碰撞层和掩码
func setup_collision_layers():
    # 玩家
    var player = $Player
    player.collision_layer = 1      # 位 0: 玩家
    player.collision_mask = 4 | 16  # 位 2: 玩家投射物，位 4: 环境
    
    # 敌人
    var enemy = $Enemy
    enemy.collision_layer = 2       # 位 1: 敌人
    enemy.collision_mask = 1 | 8 | 16  # 位 0: 玩家，位 3: 敌人投射物，位 4: 环境
    
    # 玩家投射物
    var player_projectile = $PlayerProjectile
    player_projectile.collision_layer = 4   # 位 2: 玩家投射物
    player_projectile.collision_mask = 2 | 16  # 位 1: 敌人，位 4: 环境
```

---

## 8. 物理性能优化

### 8.1 优化策略

```
✅ 物理优化清单:
□ 使用简单的碰撞形状
□ 减少活动刚体数量
□ 合理设置睡眠阈值
□ 使用碰撞层过滤
□ 避免每帧创建/销毁刚体
□ 使用对象池
□ 降低物理更新频率
□ 使用 LOD 物理
□ 禁用远处物理
□ 合并静态碰撞体
```

### 8.2 睡眠设置

```gdscript
# 刚体级只能开关"允许睡眠"与读取"当前是否在睡"
var body = RigidBody3D.new()
body.can_sleep = true    # 允许睡眠
body.sleeping = false    # 强制唤醒
```

> ⚠️ **4.x 里睡眠阈值不在刚体上**。`sleep_threshold` / `sleep_threshold_linear` / `sleep_threshold_angular` 都不是 `RigidBody3D` 的属性（3.x 的写法照搬过来会报"属性不存在"）。4.x 的睡眠阈值是**空间级 / 项目设置级**的：
>
> | 层级 | 位置 | 作用 |
> |------|------|------|
> | 项目设置 | `physics/3d/sleep_threshold_linear` | 低于此线速度（m/s）才允许入睡 |
> | 项目设置 | `physics/3d/sleep_threshold_angular` | 低于此线角速度（rad/s）才允许入睡 |
> | 项目设置 | `physics/3d/time_to_sleep` | 连续满足阈值多久后入睡（秒） |
> | 服务器层 | `PhysicsServer3D.space_set_param(space, SPACE_PARAM_BODY_LINEAR_VELOCITY_SLEEP_THRESHOLD, v)` 等 | 按空间单独设置，优先级高于项目设置 |
>
> 刚体节点上唯一与睡眠相关的两个成员是 `can_sleep`（是否允许入睡）与 `sleeping`（当前是否在睡），外加 `sleeping_state_changed` 信号。

### 8.3 求解器与关节

关节多、链条长的场景卡顿，十有八九不是"碰撞检测慢"，而是**约束求解**吃掉了预算。Godot 的物理服务器为此提供了三个关键旋钮：

```gdscript
# 1) 关节两侧的物体默认不再互相碰撞（Joint3D.exclude_nodes_from_collision，默认 true）
#    关节连的是同一副机械的两个零件时，关掉自碰撞能省下一整轮窄相位。
var joint := HingeJoint3D.new()
joint.exclude_nodes_from_collision = true

# 2) 求解优先级：同一空间里多个关节互相影响时，先解哪个
#    Joint3D.solver_priority 默认 1；数值越大越先被求解。
joint.solver_priority = 10

# 3) 服务器层的等价接口（servers/physics_3d/physics_server_3d.h）
#    joint_set_solver_priority(RID joint, int priority)
#    joint_disable_collisions_between_bodies(RID joint, bool disable)
var j_rid := joint.get_rid()
PhysicsServer3D.joint_disable_collisions_between_bodies(j_rid, true)
PhysicsServer3D.joint_set_solver_priority(j_rid, 10)
```

| 旋钮 | 位置 | 典型用法 |
|------|------|----------|
| `exclude_nodes_from_collision` | `Joint3D` 节点属性（默认 `true`） | 机械连杆之间不需要自碰撞；保持默认即可 |
| `solver_priority` | `Joint3D` 节点属性（默认 `1`） | 悬挂/底盘这类"基础"关节优先级调低，被动悬挂等调高 |
| `joint_set_solver_priority()` / `joint_disable_collisions_between_bodies()` | `PhysicsServer3D` 服务器层 | 代码里统一调参、或在运行时批量改 |

> 排查思路：关节多时先用 `Performance.get_monitor(Performance.PHYSICS_3D_COLLISION_PAIRS)` 与物理帧耗时区分"配对太多"（收窄碰撞掩码）与"求解太重"（降关节数量 / 调 `solver_priority` / 放松约束刚度）。第 32 篇给出完整流程。

---

## 9. 物理引擎性能对比

### 9.1 Godot Physics vs Jolt Physics

Godot 4.4 起把 Jolt Physics 作为内置模块随引擎分发（由第三方扩展 godot-jolt 合并而来），可在项目设置中切换。
需要注意的是，4.4 的官方文档仍将内置 Jolt 模块标注为实验性、功能尚未完全对齐，选型前应先在自己的项目上实测。

```
性能对比（⚠️ 示意数据，未附测试环境；请在目标平台自行复测）:
┌─────────────────────────────────────────────────────────────┐
│ 引擎             │ FPS    │ 物理耗时 (ms) │ 内存 (MB) │ 线程 │
├─────────────────────────────────────────────────────────────┤
│ Godot Physics    │ 58     │ 8.5           │ 120       │ 1    │
│ Jolt Physics     │ 72     │ 5.2           │ 95        │ 4    │
└─────────────────────────────────────────────────────────────┘

测试环境:
- CPU: AMD Ryzen 7 5800X
- GPU: NVIDIA RTX 3080
- RAM: 32GB
- Godot 4.4（内置 Jolt 最早随 4.4 分发，4.2/4.3 需另装 godot-jolt 扩展）
- 刚体数量：1000 个（盒体碰撞）
- 场景：封闭房间，重力下落
```

### 9.2 不同场景下的性能表现

```
场景性能对比（⚠️ 示意数据，未附测试环境；仅用于说明趋势，数值须在目标平台复测）:
┌─────────────────────────────────────────────────────────────┐
│ 场景类型          │ Godot Physics │ Jolt Physics │ 提升   │
├─────────────────────────────────────────────────────────────┤
│ 大量刚体下落      │ 45 FPS        │ 68 FPS       │ +51%   │
│ 复杂关节系统      │ 52 FPS        │ 71 FPS       │ +37%   │
│ 车辆物理          │ 60 FPS        │ 78 FPS       │ +30%   │
│ 角色控制器        │ 75 FPS        │ 82 FPS       │ +9%    │
│ 简单碰撞检测      │ 85 FPS        │ 88 FPS       │ +4%    │
└─────────────────────────────────────────────────────────────┘

结论:
- 刚体数量越多，Jolt 优势越明显
- 复杂约束场景，Jolt 多线程优势突出
- 简单场景两者差异不大
- 角色控制器两者性能接近
```

### 9.3 如何选择物理引擎

```
选择指南:
┌─────────────────────────────────────────────────────────────┐
│ 项目类型          │ 推荐引擎        │ 理由                 │
├─────────────────────────────────────────────────────────────┤
│ 小型 2D 游戏       │ Godot Physics   │ 轻量、足够用         │
│ 中型 3D 游戏       │ Godot Physics   │ 简单易用、无依赖     │
│ 大型 3D 游戏       │ Jolt Physics    │ 高性能、多线程       │
│ 物理模拟为主      │ Jolt Physics    │ 专业物理引擎         │
│ 多平台发布        │ Godot Physics   │ 兼容性更好           │
│ Web/WebAssembly   │ Godot Physics   │ 默认引擎，平台兼容性最稳妥 │
│ 移动端            │ Godot Physics   │ 功耗更低             │
└─────────────────────────────────────────────────────────────┘

注：4.6 起新建 3D 项目默认就是 Jolt Physics，上表是"如果能选，怎么选"的建议。
```

> 选型前请先读第 34 篇（Jolt 专章）与第 32 篇 8.8 节（Jolt 后端下的指标解读差异）。

### 9.4 配置 Jolt Physics

```gdscript
# 启用方式（按 Godot 版本区分）：
# 4.4 及以上：Jolt 已作为内置模块随引擎分发，无需安装插件
#   项目设置 → 物理 → 3D → 物理引擎 → Jolt Physics
# 4.0 ~ 4.3：需从 AssetLib 安装第三方扩展 godot-jolt 后，再到项目设置中切换

# 通过代码确认当前引擎
func get_physics_engine_info() -> Dictionary:
    # 取值可能是 "DEFAULT"、"GodotPhysics3D"，或 4.4 内置模块注册的 "Jolt Physics"
    # （注册名带空格，见 modules/jolt_physics/register_types.cpp）
    var engine_name := str(ProjectSettings.get_setting("physics/3d/physics_engine", "DEFAULT"))
    return {
        "engine": engine_name,
        # 用 contains 比较更稳健：不同版本/扩展的注册名可能带前缀或空格差异
        "is_jolt": engine_name.contains("Jolt"),
        "physics_ticks_per_second": Engine.physics_ticks_per_second,
    }

# 建议把实际取值打印出来，与项目设置里的选择对照一次
func debug_physics_engine() -> void:
    var info := get_physics_engine_info()
    print("物理引擎设置值：", info["engine"], "  是否 Jolt：", info["is_jolt"])

# Jolt 的调优项都是项目级配置，没有对应的运行时 API：
#   项目设置 → Physics → Jolt Physics
#   - Simulation / Worker Count：物理工作线程数
#   - Simulation / Use Enhanced Internal Edge Removal：内部边消除
#   - Contacts / Max Contact Points：单对接触点上限
```

> 注：`ProjectSettings.get_setting("physics/3d/physics_engine")` 读的是**项目设置里的选择值**，它可能仍是 `"DEFAULT"`（表示"跟随引擎默认"）而实际运行的是别的后端。要确认实际生效的后端，请打印上面 `debug_physics_engine()` 的输出，并注意 4.4 内置 Jolt 的注册名是**带空格的 `"Jolt Physics"`**——按 `"JoltPhysics3D"` 做等值比较会永远为假。

---

## 10. 物理更新频率配置

### 10.1 physics_ticks_per_second

Godot 的物理更新频率由 `physics_ticks_per_second` 参数控制，默认为 60 Hz。

```gdscript
# 查看当前物理更新频率
func get_physics_tick_rate() -> int:
    return Engine.physics_ticks_per_second

# 修改物理更新频率（不推荐运行时修改）
func set_physics_tick_rate(ticks: int):
    Engine.physics_ticks_per_second = ticks
    print("Physics tick rate set to: ", ticks, " Hz")

# 常见配置
# 60 Hz - 标准配置，适合大多数游戏
# 120 Hz - 高频率，适合快节奏动作游戏
# 30 Hz - 低频率，适合移动端或性能受限场景
```

### 10.2 固定时间步长 vs 可变时间步长

```
时间步长对比:
┌─────────────────────────────────────────────────────────────┐
│ 类型            │ 优点                │ 缺点               │
├─────────────────────────────────────────────────────────────┤
│ 固定时间步长    │ 物理稳定、可预测    │ 可能掉帧           │
│ 可变时间步长    │ 流畅、无掉帧        │ 物理不稳定         │
└─────────────────────────────────────────────────────────────┘

Godot 使用固定时间步长:
- physics_ticks_per_second = 60 → 每帧 16.67ms
- 物理更新与渲染解耦
- 使用插值平滑视觉表现
```

### 10.3 物理与渲染解耦

```gdscript
# 物理更新频率与渲染帧率独立
# 即使渲染帧率波动，物理更新保持稳定

# 插值设置（平滑视觉表现）
var body = RigidBody3D.new()
body.physics_material_override = null

# 在 _process 中使用插值位置
func _process(delta):
    # 获取插值后的变换（视觉平滑）
    var interpolated_transform = $RigidBody3D.global_transform
    
    # 或者直接查询物理服务器（PhysicsServer3D 本身就是全局单例）
    var body_rid := $RigidBody3D.get_rid()
    var direct_transform: Transform3D = PhysicsServer3D.body_get_state(
        body_rid,
        PhysicsServer3D.BODY_STATE_TRANSFORM
    )

# 时间获取
func _physics_process(delta):
    # delta 是固定的（1/60 = 0.01667）
    # 适合物理计算
    
    # 如果需要真实时间
    var real_delta = get_process_delta_time()
```

### 10.4 物理更新频率优化

```
频率配置建议:
┌─────────────────────────────────────────────────────────────┐
│ 游戏类型          │ 推荐频率 │ 理由                        │
├─────────────────────────────────────────────────────────────┤
│ 平台跳跃        │ 120 Hz    │ 精确碰撞检测                │
│ FPS 射击        │ 60 Hz     │ 标准配置、平衡              │
│ 赛车游戏        │ 120 Hz    │ 高速运动需要高频率          │
│ 策略游戏        │ 30-60 Hz  │ 物理需求低、节省性能        │
│ 移动端休闲      │ 30 Hz     │ 省电、性能优先              │
│ 格斗游戏        │ 120 Hz    │ 精确判定、帧数敏感          │
└─────────────────────────────────────────────────────────────┘

性能影响:
- 物理频率翻倍 → 物理计算量近似翻倍，但实际 CPU 增量取决于活跃刚体数量与休眠比例
- 物理频率减半 → 计算量同步下降，代价是高速物体更容易穿透
- 百分比强依赖场景与硬件，必须在目标平台实测，不能套用他人数据
```

### 10.5 物理预算系统

```gdscript
# 物理预算：按引擎实测的物理帧耗时决定是否降级
class_name PhysicsBudget
extends Node

var max_physics_time_ms: float = 8.0  # 每帧最多 8ms 用于物理
var idle_physics_ticks: int = 60      # 降级前的物理频率

func _physics_process(_delta: float) -> void:
    # 不要自测首尾时间戳：那只能测到本行的执行时间。
    # 物理帧真实耗时由引擎统计，单位是秒。
    var elapsed_ms := Performance.get_monitor(Performance.TIME_PHYSICS_PROCESS) * 1000.0

    if elapsed_ms > max_physics_time_ms:
        print("警告：物理帧耗时超出预算 %.1f ms" % elapsed_ms)
        adjust_physics_quality(elapsed_ms)

# 动态调整物理质量
func adjust_physics_quality(elapsed_ms: float) -> void:
    if elapsed_ms > max_physics_time_ms:
        if Engine.physics_ticks_per_second != 30:
            idle_physics_ticks = Engine.physics_ticks_per_second
            Engine.physics_ticks_per_second = 30
            print("已降低物理频率以维持帧率")
    elif elapsed_ms < max_physics_time_ms * 0.5 and Engine.physics_ticks_per_second == 30:
        Engine.physics_ticks_per_second = idle_physics_ticks
        print("已恢复物理频率")
```

---

## 📝 本章总结

### 核心要点

1. **Godot Physics 是内置引擎**，深度集成、持续优化
2. **物理服务器提供底层 API**，支持自定义物理行为
3. **五种物理节点类型**各有用途，选择合适的类型
4. **碰撞形状影响性能和精度**，简单形状优先
5. **物理层和掩码管理碰撞**，合理配置提升性能

### 关键术语

| 术语 | 解释 |
|------|------|
| RigidBody | 刚体，完全由物理引擎控制 |
| CharacterBody | 角色控制器，脚本控制运动 |
| Collision Layer | 碰撞层，物体所在的层 |
| Collision Mask | 碰撞掩码，物体检测哪些层 |
| Raycast | 射线投射，检测射线路径上的物体 |

---

## 🔗 延伸阅读

- **官方文档**: [Godot Physics](https://docs.godotengine.org/en/stable/tutorials/physics/index.html)
- **物理服务器**: [PhysicsServer3D](https://docs.godotengine.org/en/stable/classes/class_physicsserver3d.html)
- **刚体参考**: [RigidBody3D](https://docs.godotengine.org/en/stable/classes/class_rigidbody3d.html)
- **源码位置**: `servers/physics_3d/`（服务器接口层）, `modules/godot_physics_3d/`（实现）
- **技术博客**: [Godot 4.0 Physics Deep Dive](https://godotengine.org/article/godot-4-0-physics-deep-dive/)

---

**Godot 版本**: 4.x（基线 4.7.2；本文涉及的版本差异已在行内标注）

---

**上一篇**: [第 22 篇：渲染调试工具](/articles/22-rendering-debug-tools.md)  
**下一篇**: [第 24 篇：刚体物理](/articles/24-rigid-body-physics.md)

---

## 📋 下一章预告

**第 24 篇：刚体物理**

- 刚体运动学
- 力和冲量
- 质量和惯性
- 阻尼和重力
- 刚体优化技巧

---

*写作时间：2026-03-20*  
*字数：约 1,900 字（不含代码块）*  
*状态：✅ 完成*

---

*最后更新：2026-03-20 13:00*
