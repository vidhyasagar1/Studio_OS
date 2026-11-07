using System;
using UnityEngine;

namespace StudioOS.Game
{
    public class Interactable : MonoBehaviour
    {
        public string prompt = "Use";
        public float radius = 2f;

        public int Uses { get; private set; }

        public event Action<GameObject> Interacted;

        public bool CanInteract(Vector3 from)
        {
            return Vector3.Distance(from, transform.position) <= radius;
        }

        public void Interact(GameObject who)
        {
            Uses++;
            Interacted?.Invoke(who);
        }
    }
}
