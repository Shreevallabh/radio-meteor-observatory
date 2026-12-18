"""Build the optional viewing level and its two unlit materials in UE 5.8."""
from pathlib import Path
import unreal as ue

assets = ue.EditorAssetLibrary
materials = ue.MaterialEditingLibrary
tools = ue.AssetToolsHelpers.get_asset_tools()
folder = "/Game/Observatory"
assets.make_directory(folder)


def _load_hlsl(name):
    if "__file__" in globals():
        local = Path(__file__).with_name(name + ".hlsl")
        if local.exists():
            return local.read_text(encoding="utf-8")
    return (Path(ue.Paths.project_dir()) / "Tools" / (name + ".hlsl")).read_text(encoding="utf-8")


def build_material(name, inputs, additive=False):
    path = f"{folder}/{name}"
    expected_names = [param for param, _ in inputs]
    if assets.does_asset_exist(path):
        material = assets.load_asset(path)
        shader = materials.get_material_property_input_node(material, ue.MaterialProperty.MP_EMISSIVE_COLOR)
        if not isinstance(shader, ue.MaterialExpressionCustom):
            raise RuntimeError(f"Unexpected emissive node in {path}. Check the graph in the editor.")
        existing_names = [str(pin.get_editor_property("input_name")) for pin in shader.get_editor_property("inputs")]
        if existing_names != expected_names:
            raise RuntimeError(
                f"{path} custom input pins {existing_names} differ from expected {expected_names}; "
                "delete the asset on disk and re-run to rebuild its graph."
            )
        shader.set_editor_property("code", _load_hlsl(name))
        materials.recompile_material(material)
        assert assets.save_loaded_asset(material, False)
        return material
    else:
        material = tools.create_asset(name, folder, ue.Material, ue.MaterialFactoryNew())
    material.set_editor_property("shading_model", ue.MaterialShadingModel.MSM_UNLIT)
    material.set_editor_property("two_sided", True)
    if additive:
        material.set_editor_property("blend_mode", ue.BlendMode.BLEND_ADDITIVE)
    else:
        material.set_editor_property("is_sky", True)

    code = _load_hlsl(name)
    shader = materials.create_material_expression(material, ue.MaterialExpressionCustom, -420, 0)
    shader.set_editor_property("code", code)
    shader.set_editor_property("description", name)
    shader.set_editor_property("output_type", ue.CustomMaterialOutputType.CMOT_FLOAT3)
    pins = []
    for param, _ in inputs:
        pin = ue.CustomInput()
        pin.set_editor_property("input_name", param)
        pins.append(pin)
    shader.set_editor_property("inputs", pins)
    for index, (param, expression) in enumerate(inputs):
        source = materials.create_material_expression(material, expression, -850, index * 220)
        if expression == ue.MaterialExpressionScalarParameter:
            source.set_editor_property("parameter_name", param)
            source.set_editor_property("default_value", 0.35 if param == "FlashFrac" else 1.0)
        assert materials.connect_material_expressions(source, "", shader, param), param
    assert materials.connect_material_property(shader, "", ue.MaterialProperty.MP_EMISSIVE_COLOR)
    materials.recompile_material(material)
    assert assets.save_loaded_asset(material, False)
    return material


sky = build_material("M_NightSky", [("ToEye", ue.MaterialExpressionCameraVectorWS)])
build_material("M_RadioTrail", [("Tex", ue.MaterialExpressionTextureCoordinate),
                               ("Strength", ue.MaterialExpressionScalarParameter),
                               ("Age", ue.MaterialExpressionScalarParameter),
                               ("FlashFrac", ue.MaterialExpressionScalarParameter)], True)

level = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
actors = ue.get_editor_subsystem(ue.EditorActorSubsystem)
level_path = folder + "/L_Observatory"
if not assets.does_asset_exist(level_path):
    assert level.new_level(level_path)
    start = actors.spawn_actor_from_class(ue.PlayerStart, ue.Vector(0, 0, 100))
    dome = actors.spawn_actor_from_class(ue.StaticMeshActor, ue.Vector(0, 0, 0))
    dome.set_actor_label("Observation sky")
    mesh = dome.static_mesh_component
    mesh.set_static_mesh(assets.load_asset("/Engine/BasicShapes/Sphere"))
    mesh.set_material(0, sky)
    mesh.set_collision_enabled(ue.CollisionEnabled.NO_COLLISION)
    mesh.set_cast_shadow(False)
    dome.set_actor_scale3d(ue.Vector(1500, 1500, 1500))
    assert level.save_current_level()
ue.log("OBSERVATORY_ASSETS_READY")
