using System;
using System.Collections;
using UnityEngine;

namespace StudioOS.Game
{
    /// <summary>
    /// Runs a short scripted play-through ONLY when the player is started with -studioos-smoke (never in normal play): move, interact,
    /// get hit by the enemy, then quit with exit code 0 (pass) or 3 (fail). Every step is logged with a STUDIOOS_SMOKE prefix so the
    /// log is the evidence.
    /// </summary>
    public class SmokeRun : MonoBehaviour
    {
        public PlayerMovement player;
        public Health playerHealth;
        public PlayerInteractor interactor;
        public Interactable interactable;

        private IEnumerator Start()
        {
            if (Array.IndexOf(Environment.GetCommandLineArgs(), "-studioos-smoke") < 0) yield break;
            Debug.Log("STUDIOOS_SMOKE: start");
            Vector3 start = player.transform.position;
            player.useOverride = true;
            player.overrideInput = new Vector2(1f, 0f);
            yield return new WaitForSeconds(1.0f);
            float moved = player.transform.position.x - start.x;
            Debug.Log("STUDIOOS_SMOKE: moved_x=" + moved.ToString("F2"));

            player.overrideInput = Vector2.zero;
            player.transform.position = interactable.transform.position + new Vector3(1f, 0.5f, 0f);
            yield return new WaitForFixedUpdate();
            bool interacted = interactor.TryInteract();
            Debug.Log("STUDIOOS_SMOKE: interacted=" + interacted + " uses=" + interactable.Uses);

            float waited = 0f;
            while (playerHealth.Current == playerHealth.Max && waited < 25f)
            {
                waited += Time.deltaTime;
                yield return null;
            }
            Debug.Log("STUDIOOS_SMOKE: player_health=" + playerHealth.Current + "/" + playerHealth.Max + " after " + waited.ToString("F1") + "s");

            bool ok = moved > 0.5f && interacted && playerHealth.Current < playerHealth.Max;
            Debug.Log("STUDIOOS_SMOKE: " + (ok ? "PASS" : "FAIL"));
            Application.Quit(ok ? 0 : 3);
        }
    }
}
