using UnityEngine;

namespace StudioOS.Game
{
    public class PlayerInteractor : MonoBehaviour
    {
        public KeyCode key = KeyCode.E;

        /// <returns>true when something in range was used</returns>
        public bool TryInteract()
        {
            Interactable best = null;
            float bestDistance = float.MaxValue;
            foreach (Interactable candidate in FindObjectsOfType<Interactable>())
            {
                float d = Vector3.Distance(transform.position, candidate.transform.position);
                if (candidate.CanInteract(transform.position) && d < bestDistance)
                {
                    best = candidate;
                    bestDistance = d;
                }
            }
            if (best == null) return false;
            best.Interact(gameObject);
            return true;
        }

        private void Update()
        {
            if (Input.GetKeyDown(key)) TryInteract();
        }
    }
}
