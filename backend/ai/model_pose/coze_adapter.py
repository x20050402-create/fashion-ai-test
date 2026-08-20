from .schemas import ModelPoseSelectionResult


def model_pose_to_coze_parameters(selection: ModelPoseSelectionResult) -> dict[str, str]:
    model = selection.model
    pose = selection.pose
    return {
        "model_pose_ready": "1",
        "selected_model_id": model.model_id,
        "selected_model_name": model.model_name,
        "model_reference_image": model.reference_frontimage,
        "reference_frontimage": model.reference_frontimage,
        "reference_45_image": model.reference_45_image,
        "reference_back_image": model.reference_back_image,
        "model_prompt": model.model_prompt,
        "model_profile": model.model_profile,
        "model_hairstyle": model.hairstyle,
        "model_body_type": model.body_type,
        "model_temperament": model.temperament,
        "model_suitable_products": model.suitable_products,
        "model_fit_tags": model.fit_tags,
        "selected_pose_id": pose.pose_id,
        "selected_pose_name": pose.pose_name,
        "pose_prompt": pose.pose_prompt,
        "pose_profile": pose.pose_profile,
    }
