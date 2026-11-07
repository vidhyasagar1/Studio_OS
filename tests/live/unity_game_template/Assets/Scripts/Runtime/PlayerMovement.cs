using UnityEngine;

namespace StudioOS.Game
{
    /// <summary>Top-down movement. Input comes from the legacy axes unless useOverride is set (tests and the smoke run drive it).</summary>
    [RequireComponent(typeof(Rigidbody))]
    public class PlayerMovement : MonoBehaviour
    {
        public float speed = 5f;
        public bool useOverride;
        public Vector2 overrideInput;
        private Rigidbody body;

        public static Vector3 ComputeVelocity(Vector2 input, float speed)
        {
            if (input.sqrMagnitude < 1e-6f) return Vector3.zero;
            Vector2 dir = input.normalized;
            return new Vector3(dir.x, 0f, dir.y) * speed;
        }

        private void Awake()
        {
            body = GetComponent<Rigidbody>();
        }

        private void FixedUpdate()
        {
            if (body == null) return;
            Vector2 input = useOverride
                ? overrideInput
                : new Vector2(Input.GetAxisRaw("Horizontal"), Input.GetAxisRaw("Vertical"));
            Vector3 v = ComputeVelocity(input, speed);
            body.velocity = new Vector3(v.x, body.velocity.y, v.z);
        }
    }
}
