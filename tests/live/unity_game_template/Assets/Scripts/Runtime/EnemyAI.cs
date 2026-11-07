using UnityEngine;

namespace StudioOS.Game
{
    /// <summary>Chases the target on the ground plane and damages its Health when in range, once per cooldown.</summary>
    public class EnemyAI : MonoBehaviour
    {
        public Transform target;
        public float speed = 3f;
        public float attackRange = 1.5f;
        public int damage = 10;
        public float cooldown = 1f;
        private float nextAttack;

        public static bool ShouldAttack(float distance, float range)
        {
            return distance <= range;
        }

        public static Vector3 StepToward(Vector3 from, Vector3 to, float maxDistance)
        {
            Vector3 delta = to - from;
            delta.y = 0f;
            if (delta.magnitude <= maxDistance) return new Vector3(to.x, from.y, to.z);
            return from + delta.normalized * maxDistance;
        }

        private static Vector3 Flat(Vector3 v)
        {
            return new Vector3(v.x, 0f, v.z);
        }

        private void Update()
        {
            if (target == null) return;
            Health health = target.GetComponent<Health>();
            if (health != null && health.IsDead) return;
            float distance = Vector3.Distance(Flat(transform.position), Flat(target.position));
            if (ShouldAttack(distance, attackRange))
            {
                if (health != null && Time.time >= nextAttack)
                {
                    health.TakeDamage(damage);
                    nextAttack = Time.time + cooldown;
                }
            }
            else
            {
                transform.position = StepToward(transform.position, target.position, speed * Time.deltaTime);
            }
        }
    }
}
