import db from './src/config/db.js';

async function inspect() {
  try {
    const columns = await db('users').columnInfo();
    console.log('Users table columns:', columns);
    process.exit(0);
  } catch (err) {
    console.error('Error inspecting table:', err.message);
    process.exit(1);
  }
}

inspect();
