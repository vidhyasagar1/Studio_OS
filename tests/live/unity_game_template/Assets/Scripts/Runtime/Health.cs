using System;
using UnityEngine;

namespace StudioOS.Game
{
    /// <summary>Hit points with clamping and a single Died event. Lazy initialisation so it also works when Awake has not run (edit mode).</summary>
    public class Health : MonoBehaviour
    {
        [SerializeField] private int maxHealth = 100;
        private int current = -1;

        public event Action<Health> Died;

        public int Max => maxHealth;

        public int Current
        {
            get
            {
                if (current < 0) current = maxHealth;
                return current;
            }
        }

        public bool IsDead => Current <= 0;

        public void Configure(int max)
        {
            if (max <= 0) throw new ArgumentOutOfRangeException(nameof(max));
            maxHealth = max;
            current = max;
        }

        /// <returns>damage actually applied</returns>
        public int TakeDamage(int amount)
        {
            if (amount < 0) throw new ArgumentOutOfRangeException(nameof(amount));
            if (IsDead) return 0;
            int applied = Mathf.Min(amount, Current);
            current = Current - applied;
            if (IsDead) Died?.Invoke(this);
            return applied;
        }

        /// <returns>health actually restored</returns>
        public int Heal(int amount)
        {
            if (amount < 0) throw new ArgumentOutOfRangeException(nameof(amount));
            if (IsDead) return 0;
            int applied = Mathf.Min(amount, maxHealth - Current);
            current = Current + applied;
            return applied;
        }
    }
}
