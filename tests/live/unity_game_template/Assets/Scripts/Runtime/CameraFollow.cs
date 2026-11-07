using UnityEngine;

namespace StudioOS.Game
{
    public class CameraFollow : MonoBehaviour
    {
        public Transform target;
        public Vector3 offset = new Vector3(0f, 8f, -8f);

        public static Vector3 ComputePosition(Vector3 targetPosition, Vector3 offset)
        {
            return targetPosition + offset;
        }

        private void LateUpdate()
        {
            if (target != null) transform.position = ComputePosition(target.position, offset);
        }
    }
}
