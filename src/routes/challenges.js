import express from 'express';
import { protect, getUser } from '../middleware/auth.js';
import { catchAsync } from '../middleware/errorHandler.js';
import db from '../config/db.js';

const router = express.Router();

// Static set of challenges (can be moved to DB later)
const CHALLENGES = [
  {
    id: 'ch_h_gate',
    title: 'Hadamard Basics',
    description: 'Create a simple superposition on qubit 0.',
    starter_code: 'qc = QuantumCircuit(1)\n# Your code here\nqc.h(0)',
    expected_gates: ['h']
  },
  {
    id: 'ch_bell_state',
    title: 'Entanglement Master',
    description: 'Create a Bell state (Phi+) between qubits 0 and 1.',
    starter_code: 'qc = QuantumCircuit(2)\n# Your code here',
    expected_gates: ['h', 'cx']
  },
  {
    id: 'ch_x_gate',
    title: 'The Bit Flip',
    description: 'Flip qubit 0 from |0> to |1>.',
    starter_code: 'qc = QuantumCircuit(1)\n',
    expected_gates: ['x']
  }
];

/**
 * GET /api/challenges/daily
 * Returns today's micro-challenge.
 */
router.get('/daily', protect, catchAsync(async (req, res) => {
  const dayOfYear = Math.floor((new Date() - new Date(new Date().getFullYear(), 0, 0)) / (1000 * 60 * 60 * 24));
  const challenge = CHALLENGES[dayOfYear % CHALLENGES.length];
  res.json(challenge);
}));

/**
 * GET /api/challenges/streak
 * Computes the current user's daily streak.
 */
router.get('/streak', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const activities = await db('user_daily_activity')
    .where({ user_id: user.sub })
    .orderBy('activity_date', 'desc');

  if (activities.length === 0) return res.json({ streak: 0 });

  let streak = 0;
  let lastDate = new Date();
  lastDate.setHours(0,0,0,0);

  // If the latest activity is NOT today or yesterday, streak is broken
  const latest = new Date(activities[0].activity_date);
  latest.setHours(0,0,0,0);
  
  const diffDays = Math.floor((lastDate - latest) / (1000 * 60 * 60 * 24));
  if (diffDays > 1) return res.json({ streak: 0 });

  for (const act of activities) {
    const actDate = new Date(act.activity_date);
    actDate.setHours(0,0,0,0);
    
    // Check if consecutive
    const diff = Math.floor((lastDate - actDate) / (1000 * 60 * 60 * 24));
    if (diff === 0 || diff === 1) {
      if (act.exercises_completed > 0) {
        streak++;
        lastDate = actDate;
      }
    } else {
      break;
    }
  }

  res.json({ streak });
}));

export default router;
